//! Metadata-only normalization of an unused, completed retained seed.
//!
//! Core authenticates the original completion, source and eventless introduction
//! before calling this owner on an independent shadow artifact. This is NOT a
//! generic history rewind or ordinary Store save. The original construction
//! descriptor is immutable provenance; the normalized descriptor is distinct.
//! Selected-path guards below reuse that admitted construction evidence, not a
//! new whole-graph audit. The caller publishes its seed receipt in this same SQL
//! transaction and must roll back on any failure, including after this returns.
use super::*;
use crate::temporal_codec::{self, Bound, OPEN_END};

const CONTRACT: &str = "rhx.retained-seed-normalize.v1";
const MAX_READS: usize = 3 * (pages::MAX_HEIGHT as usize + 1) + 1;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    contract: String,
    origin_descriptor: Descriptor,
    project_id: String,
    source_cut: u64,
    introduction_cut: u64,
}

fn fail(detail: &str) -> String {
    format!("native operation=seed_normalize reason=binding_mismatch; {detail}")
}

/// No write capability is available while checking the two authenticated
/// root-selector paths and the selected temporal body through its directory.
struct Readback { db: Db, page_format: pages::PageFormat, reads: usize }
impl pages::PageIo for Readback {
    fn page_format(&self) -> pages::PageFormat { self.page_format }
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        self.reads += 1;
        if self.reads > MAX_READS {
            return Err(fail("selected-path read envelope exceeded"));
        }
        let mut q = self.db.prepare(
            "SELECT length(body),substr(body,1,?) FROM main.rhx_index_pages WHERE id=?",
            &[Bind::Int(pages::MAX_PAGE_BYTES as u64 + 1), Bind::Int(id)],
        )?;
        if !q.step()? || q.integer(0)? > pages::MAX_PAGE_BYTES as u64 {
            return Err(fail("selected page is absent or exceeds its byte envelope"));
        }
        let raw = q.blob(1)?;
        if q.step()? { return Err(fail("selected page identity is repeated")); }
        Ok(raw)
    }
    fn allocate(&mut self) -> Result<u64> { Err(fail("normalization cannot allocate pages")) }
    fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> { Err(fail("normalization cannot write pages")) }
    fn retire(&mut self, _: u64) -> Result<()> { Err(fail("normalization cannot retire pages")) }
}

/// Identifies precisely the manifest fields which this operation preserves.
/// It does not independently authenticate every page named by those fields.
fn structural_digest(manifest: &Manifest) -> Result<String> {
    let mut structure = manifest.clone();
    structure.generation = 0;
    structure.temporal.as_mut().ok_or_else(|| fail("temporal state is absent"))?.tree.latest_cut = 0;
    Ok(model::digest(&encode(&structure)?))
}

fn successor<I: pages::PageIo + ?Sized>(
    io: &mut I, original: &Manifest, profile: &str, request: &Request,
) -> Result<(Manifest, String)> {
    original.check(&request.origin_descriptor, profile)?;
    if request.contract != CONTRACT || request.project_id.is_empty()
        || request.source_cut.checked_add(1) != Some(request.introduction_cut)
        || request.introduction_cut > i64::MAX as u64
        || original.generation != 1 || request.origin_descriptor.generation != 1
        || original.next_page == 0 || original.next_page > i64::MAX as u64
    {
        return Err(fail("request is not the original generation-one eventless introduction"));
    }
    if original.ordinary_posting_segments.is_some() || original.temporal.as_ref().is_some_and(|state| state.posting_segments.is_some()) {
        return Err(fail("seed normalization requires an original unsegmented construction"));
    }
    let temporal = original.temporal.as_ref().ok_or_else(|| fail("temporal state is absent"))?;
    let tree = &temporal.tree;
    if temporal.project_id != request.project_id || tree.latest_cut != request.introduction_cut
        || tree.current_root == 0 || tree.current_root >= original.next_page
        || tree.directory.is_none() || tree.roots_at_cut.is_none()
    {
        return Err(fail("project, temporal horizon, root or allocator differs"));
    }
    tree.config.check()?;
    // Generation-one provenance excludes changed child lifetimes at B+1; an
    // unchanged root ID alone would NOT prove that fact for an arbitrary tree.
    let (last_cut, last_root) = pages::seek(io, tree.roots_at_cut.as_ref(), None, true, false)?
        .ok_or_else(|| fail("root history is absent"))?;
    let last_cut = u64::from_be_bytes(last_cut.try_into().map_err(|_| fail("root-history cut is malformed"))?);
    if last_cut > request.source_cut || last_root != tree.current_root.to_be_bytes() {
        return Err(fail("root history extends beyond the source or differs from current root"));
    }
    let (_, selected) = pages::seek(io, tree.roots_at_cut.as_ref(), Some(&request.source_cut.to_be_bytes()), true, false)?
        .ok_or_else(|| fail("source cut has no authenticated root"))?;
    if selected != tree.current_root.to_be_bytes() {
        return Err(fail("source cut differs from current root"));
    }
    let raw = crate::temporal_directory::read_authenticated(io, &tree.directory, tree.current_root)?;
    let node = temporal_codec::decode(tree.current_root, &raw, &tree.config)?;
    if node.lo != Bound::Minus || node.hi != Bound::Plus
        || node.born > request.source_cut || node.end != OPEN_END
    {
        return Err(fail("current root does not cover the unchanged open source endpoint"));
    }
    let structure = structural_digest(original)?;
    let mut next = original.clone();
    next.generation = 2;
    next.temporal.as_mut().unwrap().tree.latest_cut = request.source_cut;
    next.check(&next.descriptor()?, profile)?;
    if structural_digest(&next)? != structure {
        return Err(fail("normalization changed protected manifest structure"));
    }
    Ok((next, structure))
}

pub(super) fn normalize(db: Db, profile: &str, page_format: pages::PageFormat, value: Value) -> Result<Value> {
    if !db.in_transaction() { return Err(fail("normalization requires its explicit outer transaction")); }
    let request: Request = serde_json::from_value(value).map_err(|_| fail("closed request shape differs"))?;
    // A prior abort does not authorize reusing unreconciled transaction scratch.
    let mut exists = db.prepare("SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='rhx_stage_control'", &[])?;
    let has_control = exists.step()?;
    drop(exists);
    if has_control && db.prepare("SELECT 1 FROM temp.rhx_stage_control LIMIT 1", &[])?.step()? {
        return Err(fail("ordinary stage control is still active"));
    }
    let (original, next_page) = State::committed(db, &request.origin_descriptor)?;
    let mut io = Readback { db, page_format, reads: 0 };
    let (next, structure) = successor(&mut io, &original, profile, &request)?;
    let original_bytes = encode(&original)?;
    let next_bytes = encode(&next)?;
    db.execute_exact(
        "UPDATE main.rhx_index_meta SET manifest=? WHERE singleton=1 AND manifest=? AND next_page=?",
        &[Bind::Blob(&next_bytes), Bind::Blob(&original_bytes), Bind::Int(next_page)], 1,
    )?;
    Ok(json!({"contract":CONTRACT, "origin_descriptor":request.origin_descriptor,
        "descriptor":next.descriptor()?, "project_id":request.project_id,
        "source_cut":request.source_cut, "introduction_cut":request.introduction_cut,
        "structural_digest":structure, "next_page":next_page,
        "page_writes":0, "blob_writes":0, "reference_writes":0, "requires_outer_commit":true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::compact_dictionary::CompactState;
    use sha2::{Digest, Sha256};

    #[derive(Default)]
    struct Memory { pages: BTreeMap<u64, Vec<u8>>, next: u64, reads: usize, page_format: pages::PageFormat }
    impl pages::PageIo for Memory {
        fn page_format(&self) -> pages::PageFormat { self.page_format }
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.reads += 1;
            self.pages.get(&id).cloned().ok_or_else(|| "missing page".into())
        }
        fn allocate(&mut self) -> Result<u64> { self.next += 1; Ok(self.next) }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> { self.pages.insert(id, raw); Ok(()) }
        fn retire(&mut self, id: u64) -> Result<()> { self.pages.remove(&id); Ok(()) }
    }
    fn fixture(born: u64, end: u64, root_cut: u64) -> (Memory, Manifest, Request) {
        fixture_in_format(born, end, root_cut, pages::PageFormat::LegacyV2)
    }
    fn fixture_in_format(born: u64, end: u64, root_cut: u64, page_format: pages::PageFormat) -> (Memory, Manifest, Request) {
        let config = crate::temporal_codec::Config::default();
        let node = temporal_codec::Node { id:1, height:0, lo:Bound::Minus, hi:Bound::Plus,
            born, end, body:temporal_codec::Body::Leaf(Vec::new()) };
        let raw = temporal_codec::encode(&node, &config).unwrap();
        let mut h = Sha256::new();
        h.update(b"rhx.temporal-stable-page-directory.v1\0");
        h.update(1u64.to_be_bytes()); h.update(&raw);
        let mut io = Memory { next:1, page_format, ..Default::default() };
        io.pages.insert(1, raw);
        let directory = pages::edit(&mut io, None, &[pages::Change { key:1u64.to_be_bytes().to_vec(),
            expected:None, new:Some(h.finalize().to_vec()) }]).unwrap();
        let roots_at_cut = pages::edit(&mut io, None, &[pages::Change { key:root_cut.to_be_bytes().to_vec(),
            expected:None, new:Some(1u64.to_be_bytes().to_vec()) }]).unwrap();
        let mut original = Manifest::empty("profile".into());
        original.next_page = io.next + 1;
        original.temporal = Some(TemporalState::from_bulk("project".into(), crate::temporal::Tree {
            config, latest_cut:8, current_root:1, directory, roots_at_cut,
        }, None, None, None, 1, CompactState::default()).unwrap());
        let request = Request { contract:CONTRACT.into(), origin_descriptor:original.descriptor().unwrap(),
            project_id:"project".into(), source_cut:7, introduction_cut:8 };
        (io, original, request)
    }
    #[test]
    fn seed_normalize_reads_both_explicit_formats_and_rejects_compact_as_legacy() {
        for page_format in [pages::PageFormat::LegacyV2, pages::PageFormat::CompactV3] {
            let (mut io, original, request) = fixture_in_format(0, OPEN_END, 0, page_format);
            let before = io.pages.clone();
            let (next, _) = successor(&mut io, &original, "profile", &request).unwrap();
            assert_eq!(next.temporal.as_ref().unwrap().tree.latest_cut, 7);
            assert_eq!(io.pages, before);
        }
        let (mut io, original, request) = fixture_in_format(0, OPEN_END, 0, pages::PageFormat::CompactV3);
        io.page_format = pages::PageFormat::LegacyV2;
        assert!(successor(&mut io, &original, "profile", &request).is_err());
    }
    #[test]
    fn seed_normalize_changes_only_generation_and_horizon() {
        let (mut io, original, request) = fixture(0, OPEN_END, 0);
        let pages = io.pages.clone(); let allocator = io.next;
        let (next, structure) = successor(&mut io, &original, "profile", &request).unwrap();
        assert_eq!(next.generation, 2);
        assert_eq!(next.temporal.as_ref().unwrap().tree.latest_cut, 7);
        assert_eq!(structure, structural_digest(&original).unwrap());
        assert_eq!(structure, structural_digest(&next).unwrap());
        assert_ne!(next.descriptor().unwrap(), original.descriptor().unwrap());
        assert_eq!(io.pages, pages); assert_eq!(io.next, allocator);
        assert!(io.reads <= MAX_READS);
        assert!(successor(&mut io, &next, "profile", &request).is_err());
    }
    #[test]
    fn seed_normalize_rejects_unbound_advanced_and_wrong_cut() {
        let (mut io, original, mut request) = fixture(0, OPEN_END, 0);
        request.project_id = "other".into();
        assert!(successor(&mut io, &original, "profile", &request).is_err());
        request.project_id = "project".into(); request.source_cut = 6;
        assert!(successor(&mut io, &original, "profile", &request).is_err());
        request.source_cut = 7;
        assert!(successor(&mut io, &original, "different", &request).is_err());
        let mut advanced = original.clone(); advanced.generation = 2;
        request.origin_descriptor = advanced.descriptor().unwrap();
        assert!(successor(&mut io, &advanced, "profile", &request).is_err());
        request.origin_descriptor = original.descriptor().unwrap();
        request.origin_descriptor.root_digest = "0".repeat(64);
        assert!(successor(&mut io, &original, "profile", &request).is_err());
    }
    #[test]
    fn seed_normalize_rejects_future_closed_missing_and_corrupt_roots() {
        for (born, end, cut) in [(0, OPEN_END, 8), (8, OPEN_END, 0), (0, 8, 0)] {
            let (mut io, original, request) = fixture(born, end, cut);
            assert!(successor(&mut io, &original, "profile", &request).is_err());
        }
        let (mut io, original, request) = fixture(0, OPEN_END, 0);
        io.pages.get_mut(&1).unwrap()[0] ^= 1;
        assert!(successor(&mut io, &original, "profile", &request).is_err());
        io.pages.remove(&1);
        assert!(successor(&mut io, &original, "profile", &request).is_err());
    }
}
