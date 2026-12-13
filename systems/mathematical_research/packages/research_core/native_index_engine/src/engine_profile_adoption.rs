//! One explicit, eventless serving-profile transition on the Store's outer
//! transaction. The original migration witness remains immutable. This closed
//! binding is authenticated by the successor Manifest, without a recursive
//! successor-descriptor/journal digest. Python's Store owner authenticates the
//! complete source tail and closed writer before invoking this native operation.
use super::*;

const OPERATION: &str = "native_compact_page_profile_adoption";
const POSTING_SEGMENT_OPERATION: &str = "native_posting_segment_profile_adoption";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Step {
    CompactPages,
    PostingSegments,
}

impl Step {
    fn formats(self) -> (&'static str, &'static str, u32) {
        match self {
            Self::CompactPages => (LEGACY_FORMAT_ID, PREDECESSOR_FORMAT_ID, 12),
            Self::PostingSegments => (PREDECESSOR_FORMAT_ID, FORMAT_ID, 13),
        }
    }
    fn profiles(self, state: &State) -> (&str, &str) {
        match self {
            Self::CompactPages => (&state.legacy_profile, &state.predecessor_profile),
            Self::PostingSegments => (&state.predecessor_profile, &state.profile),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct SourceTail {
    project_id: String,
    project_commit: u64,
    root_digest: String,
    transition_head_digest: String,
    canonical_authority_digest: String,
    schema_version: u32,
    root_digest_version: u32,
    current_dependency_root_digest: String,
    current_dependency_entry_count: u64,
    capture_coverage_root_digest: String,
    capture_coverage_entry_count: u64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Binding {
    contract_version: u32,
    operation: String,
    project_id: String,
    root_identity: String,
    source_tail: SourceTail,
    previous_index_descriptor: Descriptor,
    original_witness_sha256: String,
    source_format_id: String,
    target_format_id: String,
    source_profile_digest: String,
    target_profile_digest: String,
    command_id: String,
    actor: String,
    writer_epoch: u64,
    created_at: String,
    qualification_sha256: String,
}

impl Binding {
    fn step(&self) -> Result<Step> {
        match self.operation.as_str() {
            OPERATION => Ok(Step::CompactPages),
            POSTING_SEGMENT_OPERATION => Ok(Step::PostingSegments),
            _ => Err("native profile adoption operation is unknown".into()),
        }
    }
    pub(super) fn source_cut(&self) -> u64 { self.source_tail.project_commit }

    pub(super) fn check_step(&self, expected: Step) -> Result<()> {
        if self.step()? != expected { return Err("native profile binding occupies the wrong manifest field".into()); }
        Ok(())
    }
    pub(super) fn check_profiles(&self, current_profile: &str, legacy_profile: &str) -> Result<()> {
        if self.source_profile_digest != legacy_profile || self.target_profile_digest != current_profile {
            return Err("native profile adoption differs from configured source/target profiles".into());
        }
        Ok(())
    }
    fn check_shape(&self) -> Result<()> {
        let (source, target, schema) = self.step()?.formats();
        if self.contract_version != 1
            || self.source_format_id != source || self.target_format_id != target
            || self.source_profile_digest == self.target_profile_digest
            || [&self.project_id, &self.root_identity, &self.command_id, &self.actor, &self.created_at]
                .into_iter().any(|text| text.is_empty() || text.chars().count() > 4096)
            // All fields are closed integers/strings/maps. Key ordering does
            // not affect canonical UTF-8 byte length; typed encoding has the
            // same escapes/separators as the Store's canonical payload.
            || encode(self)?.len() > 16384
            || self.writer_epoch == 0 || self.writer_epoch > i64::MAX as u64
            || self.source_tail.project_id != self.project_id
            || self.source_tail.schema_version != schema || self.source_tail.root_digest_version != 6
            || self.source_tail.project_commit >= i64::MAX as u64
            || self.source_tail.current_dependency_entry_count > i64::MAX as u64
            || self.source_tail.capture_coverage_entry_count > i64::MAX as u64
            || self.previous_index_descriptor.contract_version != 1
            || self.previous_index_descriptor.prototype != TAG
            || self.previous_index_descriptor.projection_profile_digest != self.source_profile_digest
            || self.previous_index_descriptor.generation == 0
            || self.previous_index_descriptor.generation == u64::MAX
            || [
                &self.source_tail.root_digest, &self.source_tail.transition_head_digest,
                &self.source_tail.canonical_authority_digest,
                &self.source_tail.current_dependency_root_digest,
                &self.source_tail.capture_coverage_root_digest,
                &self.previous_index_descriptor.root_digest, &self.original_witness_sha256,
                &self.source_profile_digest, &self.target_profile_digest, &self.qualification_sha256,
            ].into_iter().any(|digest| !is_digest(digest))
        { return Err("native profile adoption closed source/binding shape differs".into()); }
        Ok(())
    }

    fn check_source(&self, manifest: &Manifest, current_profile: &str, legacy_profile: &str) -> Result<()> {
        self.check_shape()?;
        self.check_profiles(current_profile, legacy_profile)?;
        manifest.check(&self.previous_index_descriptor, legacy_profile)?;
        let temporal = manifest.temporal.as_ref().ok_or("native profile adoption requires temporal source custody")?;
        if manifest.posting_segment_profile_adoption.is_some()
            || (self.step()? == Step::CompactPages && manifest.profile_adoption.is_some())
            || temporal.project_id != self.project_id || temporal.tree.latest_cut != self.source_tail.project_commit
        { return Err("native profile adoption differs from the exact legacy project/cut/profile".into()); }
        Ok(())
    }

    pub(super) fn check_manifest(&self, manifest: &Manifest) -> Result<()> {
        self.check_shape()?;
        let temporal = manifest.temporal.as_ref().ok_or("native adopted manifest requires temporal custody")?;
        let newer = manifest.posting_segment_profile_adoption.as_ref();
        let profile_at_step = if self.step()? == Step::CompactPages {
            newer.map_or(&manifest.profile, |binding| &binding.source_profile_digest)
        } else {
            &manifest.profile
        };
        if self.step()? == Step::CompactPages && newer.is_some_and(|b|
            b.project_id != self.project_id || b.root_identity != self.root_identity
                || b.original_witness_sha256 != self.original_witness_sha256
                || b.writer_epoch <= self.writer_epoch
                || b.source_tail.project_commit <= self.source_tail.project_commit
                || b.previous_index_descriptor.generation <= self.previous_index_descriptor.generation
        ) {
            return Err("native consecutive adoptions differ from their original custody".into());
        }
        if profile_at_step != &self.target_profile_digest
            || manifest.generation <= self.previous_index_descriptor.generation
            || temporal.project_id != self.project_id
            || temporal.tree.latest_cut <= self.source_tail.project_commit
        { return Err("native adopted manifest differs from its immutable profile binding".into()); }
        Ok(())
    }
}

impl State {
    pub(super) fn adopt_profile(&mut self, db: Db, request: &Value) -> Result<Value> {
        let started = Instant::now();
        let result = self.adopt_profile_inner(db, request);
        record_elapsed(&mut self.metrics, "profile_adopt", started, result.is_err());
        if result.is_err() {
            if let Some(stage) = self.stage.as_mut() { stage.poisoned = true; }
        }
        result
    }

    fn adopt_profile_inner(&mut self, db: Db, request: &Value) -> Result<Value> {
        if self.stage.is_some() || self.bulk_driver.is_some() || self.bulk_assembly.is_some() {
            return Err("native profile adoption requires an otherwise idle connection".into());
        }
        let binding: Binding = serde_json::from_value(request.clone())
            .map_err(|_| "native profile adoption has a different closed shape")?;
        let step = binding.step()?;
        let (from_profile, to_profile) = step.profiles(self);
        let (source, _) = Self::committed(db, &binding.previous_index_descriptor)?;
        self.check_adoption_profiles(&source)?;
        binding.check_source(&source, to_profile, from_profile)?;
        let target_profile = to_profile.to_owned();
        let previous_cut = binding.source_tail.project_commit;
        let target_cut = previous_cut.checked_add(1).ok_or("native adoption cut overflow")?;
        self.begin_stage_for_profile(db, Some(binding.previous_index_descriptor.clone()), Some(step))?;
        let stage = self.stage.as_mut().ok_or("native adoption stage absent")?;
        Self::stage_check(db, stage)?;
        stage.manifest.profile = target_profile.clone();
        match step {
            Step::CompactPages => stage.manifest.profile_adoption = Some(binding),
            Step::PostingSegments => stage.manifest.posting_segment_profile_adoption = Some(binding),
        }
        // Reuse the existing exact empty temporal transition. It authenticates
        // the current root and advances the horizon, but must not rewrite any
        // ordinary/temporal page or allocate replacement physical identities.
        let old_next = stage.next_page;
        let old_roots = encode(&stage.manifest.roots)?;
        let temporal = stage.manifest.temporal.as_mut().ok_or("native adoption temporal state absent")?;
        let mut expected_temporal = temporal.clone();
        expected_temporal.tree.latest_cut = target_cut;
        {
            let mut view = View {
                db, overlay: true, next_page: &mut stage.next_page,
                page_format: pages::PageFormat::CompactV3,
                metrics: &mut self.metrics, work: None,
                pages: page_cache::Cache::default(), page_sql: page_sql::Pool::new(db, true),
                read_pages: None, read_content: None, write_pages: Some(pages::WriteCache::default()),
                inventory: None,
                temporal_scratch: temporal_index::scratch::Pool::default(),
            };
            temporal_index::advance(&mut view, temporal, target_cut, &[])?;
        }
        if encode(temporal)? != encode(&expected_temporal)? {
            return Err("native profile adoption attempted to change the frozen temporal roots".into());
        }
        if step == Step::PostingSegments {
            // The empty v3 advance authenticated the old temporal root. Its
            // allocator cutoffs and all physical base roots still equal the
            // predecessor's, while latest_cut now includes this eventless cut.
            temporal_index::bind_posting_base(temporal, previous_cut, target_cut)?;
            // Check the hook's one authorized addition against every
            // serialized predecessor field, including future physical roots.
            let mut unchanged = serde_json::to_value(&*temporal).map_err(|e| e.to_string())?;
            unchanged.as_object_mut().and_then(|fields| fields.remove("posting_segments"))
                .ok_or("native posting-segment adoption lacks its initial temporal binding")?;
            if unchanged != serde_json::to_value(&expected_temporal).map_err(|e| e.to_string())? {
                return Err("native posting-segment adoption changed frozen temporal custody".into());
            }
            engine_posting_segments::bind_ordinary_base(&mut stage.manifest, previous_cut, target_cut)?;
        }
        if stage.next_page != old_next || encode(&stage.manifest.roots)? != old_roots
            || db.count("SELECT count(*) FROM temp.rhx_stage_pages")? != 0
            || db.count("SELECT count(*) FROM temp.rhx_stage_blobs")? != 0
            || db.count("SELECT count(*) FROM temp.rhx_stage_blob_refs")? != 0
        { return Err("native profile adoption attempted a nonempty physical/source transition".into()); }
        stage.manifest.next_page = stage.next_page;
        let successor = stage.manifest.descriptor()?;
        stage.manifest.check(&successor, &target_profile)?;
        serde_json::to_value(successor).map_err(|error| error.to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> (Manifest, Binding) {
        let legacy = "a".repeat(64);
        let current = "b".repeat(64);
        let mut source = Manifest::empty(legacy.clone());
        source.generation = 19;
        source.temporal = Some(TemporalState {
            project_id: "project".into(),
            tree: crate::temporal::Tree {
                config: crate::temporal::Config::default(), latest_cut: 23, current_root: 1,
                directory: None, roots_at_cut: None,
            },
            terms: None, owner_keys: None, targets: None, next_term: 1,
            compact: crate::compact_dictionary::CompactState::default(),
            posting_segments: None,
        });
        let binding = Binding {
            contract_version: 1, operation: OPERATION.into(), project_id: "project".into(),
            root_identity: "root".into(),
            source_tail: SourceTail {
                project_id: "project".into(), project_commit: 23, root_digest: "c".repeat(64),
                transition_head_digest: "d".repeat(64), canonical_authority_digest: "e".repeat(64),
                schema_version: 12, root_digest_version: 6,
                current_dependency_root_digest: "f".repeat(64), current_dependency_entry_count: 7,
                capture_coverage_root_digest: "1".repeat(64), capture_coverage_entry_count: 9,
            },
            previous_index_descriptor: source.descriptor().unwrap(), original_witness_sha256: "2".repeat(64),
            source_format_id: LEGACY_FORMAT_ID.into(), target_format_id: PREDECESSOR_FORMAT_ID.into(),
            source_profile_digest: legacy, target_profile_digest: current,
            command_id: "adoption-command".into(), actor: "operator".into(), writer_epoch: 5,
            created_at: "2026-10-22T00:00:00Z".into(), qualification_sha256: "3".repeat(64),
        };
        (source, binding)
    }

    #[test]
    fn profile_adoption_checks_exact_source_cut_profile_and_descriptor() {
        let (source, binding) = fixture();
        binding.check_source(&source, &"b".repeat(64), &"a".repeat(64)).unwrap();
        let mut wrong = binding.clone(); wrong.source_tail.project_commit += 1;
        assert!(wrong.check_source(&source, &"b".repeat(64), &"a".repeat(64)).is_err());
        let mut wrong = binding.clone(); wrong.previous_index_descriptor.generation += 1;
        assert!(wrong.check_source(&source, &"b".repeat(64), &"a".repeat(64)).is_err());
        let mut wrong = binding.clone(); wrong.project_id = "another".into();
        assert!(wrong.check_source(&source, &"b".repeat(64), &"a".repeat(64)).is_err());
        assert!(binding.check_source(&source, &"c".repeat(64), &"a".repeat(64)).is_err());
        assert!(binding.check_source(&source, &"b".repeat(64), &"c".repeat(64)).is_err());
    }

    #[test]
    fn profile_adoption_manifest_authenticates_immutable_nonrecursive_binding() {
        let (mut successor, binding) = fixture();
        let original_roots = encode(&successor.roots).unwrap();
        successor.profile = binding.target_profile_digest.clone();
        successor.generation += 1;
        successor.temporal.as_mut().unwrap().tree.latest_cut += 1;
        successor.profile_adoption = Some(binding.clone());
        let descriptor = successor.descriptor().unwrap();
        successor.check(&descriptor, &binding.target_profile_digest).unwrap();
        assert_eq!(original_roots, encode(&successor.roots).unwrap());
        let mut changed = successor.clone();
        changed.profile_adoption.as_mut().unwrap().qualification_sha256 = "4".repeat(64);
        assert_ne!(changed.descriptor().unwrap(), descriptor);
        let mut value = serde_json::to_value(&binding).unwrap();
        value["successor_index_descriptor"] = serde_json::to_value(&descriptor).unwrap();
        assert!(serde_json::from_value::<Binding>(value).is_err());
        let mut value = serde_json::to_value(&binding).unwrap();
        value["source_tail"]["unbound"] = json!(true);
        assert!(serde_json::from_value::<Binding>(value).is_err());
        // The original binary's closed Manifest has no adoption field and
        // rejects the successor before interpreting newly encoded pages.
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        #[allow(dead_code)]
        struct LegacyManifest {
            profile: String, generation: u64, next_page: u64,
            roots: BTreeMap<String, Option<pages::Root>>, temporal: Option<TemporalState>,
        }
        assert!(serde_json::from_slice::<LegacyManifest>(&encode(&successor).unwrap()).is_err());
        let (legacy, _) = fixture();
        assert!(serde_json::from_slice::<LegacyManifest>(&encode(&legacy).unwrap()).is_ok());
    }

    #[test]
    fn profile_adoption_rejects_malformed_closed_binding_and_stale_horizon() {
        let (source, binding) = fixture();
        for key in ["original_witness_sha256", "qualification_sha256", "source_profile_digest", "target_profile_digest"] {
            let mut raw = serde_json::to_value(&binding).unwrap(); raw[key] = json!("invalid");
            assert!(serde_json::from_value::<Binding>(raw).unwrap().check_shape().is_err());
        }
        let mut invalid = binding.clone(); invalid.writer_epoch = 0;
        assert!(invalid.check_shape().is_err());
        let mut invalid = binding.clone(); invalid.source_tail.project_commit = i64::MAX as u64;
        assert!(invalid.check_shape().is_err());
        let mut successor = source.clone(); successor.profile = binding.target_profile_digest.clone();
        successor.generation += 1; successor.profile_adoption = Some(binding.clone());
        assert!(binding.check_manifest(&successor).is_err());
        successor.temporal.as_mut().unwrap().tree.latest_cut += 1;
        binding.check_manifest(&successor).unwrap();
        let value = serde_json::to_value(successor.profile_adoption.as_ref().unwrap()).unwrap();
        assert_eq!(value, serde_json::to_value(binding).unwrap());
    }

    #[test]
    fn profile_adoption_read_format_is_selected_by_configured_digest_only() {
        let state = State { profile: "b".repeat(64), legacy_profile: "a".repeat(64), ..Default::default() };
        assert!(matches!(state.page_format_for_profile(&"a".repeat(64)).unwrap(), pages::PageFormat::LegacyV2));
        assert!(matches!(state.page_format_for_profile(&"b".repeat(64)).unwrap(), pages::PageFormat::CompactV3));
        assert!(state.page_format_for_profile(&"c".repeat(64)).is_err());
        assert!(State::default().page_format_for_profile("").is_err());
    }

    #[test]
    fn configured_profile_requires_its_own_complete_posting_basis() {
        let (compact, _) = fixture();
        let current = "4".repeat(64);
        let state = State { profile:current.clone(), predecessor_profile:compact.profile.clone(), ..Default::default() };
        state.check_adoption_profiles(&compact).unwrap();
        let mut future=compact.clone();
        future.profile=current;
        assert!(state.check_adoption_profiles(&future).is_err());
        let cut=future.temporal.as_ref().unwrap().tree.latest_cut;
        temporal_index::bind_rebuilt_postings(&mut future,cut).unwrap();
        state.check_adoption_profiles(&future).unwrap();
        future.profile=compact.profile;
        assert!(state.check_adoption_profiles(&future).is_err());
    }

    #[test]
    fn posting_adoption_preserves_both_original_histories_and_rejects_invalid_chain() {
        let (legacy, compact) = fixture();
        let v4 = "3".repeat(64);
        let state = State {
            profile: v4.clone(), predecessor_profile: compact.target_profile_digest.clone(),
            legacy_profile: compact.source_profile_digest.clone(), ..Default::default()
        };
        for adopted_from_v2 in [false, true] {
            let mut middle = legacy.clone();
            middle.profile = state.predecessor_profile.clone();
            middle.generation += 1;
            middle.temporal.as_mut().unwrap().tree.latest_cut += 1;
            if adopted_from_v2 { middle.profile_adoption = Some(compact.clone()); }
            let mut segments = compact.clone();
            segments.operation = POSTING_SEGMENT_OPERATION.into();
            segments.source_format_id = PREDECESSOR_FORMAT_ID.into();
            segments.target_format_id = FORMAT_ID.into();
            segments.source_profile_digest = state.predecessor_profile.clone();
            segments.target_profile_digest = state.profile.clone();
            segments.source_tail.project_commit += 1;
            segments.source_tail.schema_version = 13;
            segments.writer_epoch += 1;
            segments.previous_index_descriptor = middle.descriptor().unwrap();
            segments.check_source(&middle, &state.profile, &state.predecessor_profile).unwrap();
            for mutate in [0,1,2] {
                let mut bad = segments.clone();
                match mutate {
                    0 => bad.source_tail.schema_version = 12,
                    1 => bad.source_tail.project_commit += 1,
                    _ => bad.previous_index_descriptor.root_digest = "7".repeat(64),
                }
                assert!(bad.check_source(&middle,&state.profile,&state.predecessor_profile).is_err());
            }
            let mut successor = middle.clone();
            successor.profile = state.profile.clone();
            successor.generation += 1;
            successor.temporal.as_mut().unwrap().tree.latest_cut += 1;
            successor.posting_segment_profile_adoption = Some(segments.clone());
            let cut = segments.source_tail.project_commit;
            temporal_index::bind_posting_base(successor.temporal.as_mut().unwrap(), cut, cut + 1).unwrap();
            engine_posting_segments::bind_ordinary_base(&mut successor, cut, cut + 1).unwrap();
            let descriptor = successor.descriptor().unwrap();
            successor.check(&descriptor, &state.profile).unwrap();
            state.check_adoption_profiles(&successor).unwrap();
            assert_eq!(successor.profile_adoption.is_some(), adopted_from_v2);
            assert_eq!(segments.previous_index_descriptor, middle.descriptor().unwrap());
            assert!(segments.check_source(&successor,&state.profile,&state.predecessor_profile).is_err());
            let mut cross = successor.clone();
            cross.profile_adoption = Some(segments.clone());
            assert!(cross.check(&cross.descriptor().unwrap(), &state.profile).is_err());
            if adopted_from_v2 {
                for mutate in [0,1,2,3] {
                    let mut wrong_chain = successor.clone();
                    let after = wrong_chain.posting_segment_profile_adoption.as_mut().unwrap();
                    match mutate {
                        0 => after.original_witness_sha256 = "8".repeat(64),
                        1 => after.root_identity = "other root".into(),
                        2 => after.writer_epoch = compact.writer_epoch,
                        _ => after.source_tail.project_commit = compact.source_tail.project_commit,
                    }
                    assert!(wrong_chain.check(&wrong_chain.descriptor().unwrap(), &state.profile).is_err());
                }
            }
        }
    }

    #[test]
    fn profile_adoption_bounds_match_store_unicode_and_canonical_envelope() {
        let (_, binding) = fixture();
        let mut boundary = binding.clone(); boundary.actor = "a".repeat(4096);
        boundary.check_shape().unwrap();
        boundary.actor.push('a');
        assert!(boundary.check_shape().is_err());
        // Count characters, not UTF-8 bytes, but retain the aggregate byte cap.
        let mut unicode = binding.clone(); unicode.actor = "二".repeat(4096);
        unicode.check_shape().unwrap();
        unicode.root_identity = "二".repeat(4096);
        assert!(unicode.check_shape().is_err());
    }

    #[test]
    fn profile_adoption_construction_selects_explicit_legacy_or_current() {
        let state = State { profile: "b".repeat(64), legacy_profile: "a".repeat(64), ..Default::default() };
        let control = json!({"action":"inspect"});
        if posting_segments::BULK_READY {
            let (profile, mode, request) = state.construction_request(&control).unwrap();
            assert_eq!(profile, state.profile);
            assert!(matches!(mode, pages::PageFormat::CompactV3));
            assert_eq!(request, control);
        } else {
            assert!(state.construction_request(&control).is_err());
        }
        let (profile, mode, request) = state.construction_request(&json!({"action":"inspect","format_id":PREDECESSOR_FORMAT_ID})).unwrap();
        assert_eq!(profile, state.predecessor_profile);
        assert!(matches!(mode, pages::PageFormat::CompactV3));
        assert_eq!(request, control);
        let (profile, mode, request) = state.construction_request(&json!({"action":"inspect","format_id":LEGACY_FORMAT_ID})).unwrap();
        assert_eq!(profile, state.legacy_profile);
        assert!(matches!(mode, pages::PageFormat::LegacyV2));
        assert_eq!(request, json!({"action":"inspect"}));
        for bad in [Value::Null, json!(false), json!("unknown")] {
            assert!(state.construction_request(&json!({"action":"inspect","format_id":bad})).is_err());
        }
    }
}
