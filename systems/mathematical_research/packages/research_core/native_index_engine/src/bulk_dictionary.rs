//! Canonical-order compact dictionary reduction without online page edits.
//!
//! Input keys are `input_prefix + canonical bytes`. Owner/target values are their
//! complete 32-byte digests; term values are the single kind byte 0=head,
//! 1=lexical. Inputs may repeat adjacent identical records across queue refills.
//! The caller commits outputs, dequeues and this cursor together, and discards
//! all three on an error. IDs are allocated in canonical order, never hash order.
//!
//! Outputs are ordinary-builder Entry JSON with the complete actual map key as
//! the output key suffix. By-ID and term canonical outputs are ordered already.
//! Owner/target digest-keyed outputs REQUIRE native external sorting and duplicate
//! rejection before ordinary assembly: canonical ordering is not digest ordering.
//! Distinct identities colliding on a digest yield unequal full-map bytes and
//! different by-digest IDs; that mandatory reduction must reject the collision.
//! `complete` below means this canonical reduction finished, NOT that collision
//! checking, dictionary packing, cross-root qualification or publication finished.

use crate::{
    bulk_assembly::{self, BulkIo, Result},
    model, pages, temporal, temporal_codec,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum DictionaryKind {
    Owner,
    Target,
    Term,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum DictionaryOutput {
    ByDigest,
    ById,
    Full,
    ByCanonical,
}

impl DictionaryKind {
    fn first_id(self) -> u64 {
        if self == Self::Target { 2 } else { 1 }
    }
    fn tag(self) -> &'static [u8] {
        match self {
            Self::Owner => b"owner",
            Self::Target => b"target",
            Self::Term => b"term",
        }
    }
    fn outputs(self) -> &'static [DictionaryOutput] {
        match self {
            Self::Owner | Self::Target => &[
                DictionaryOutput::ByDigest,
                DictionaryOutput::ById,
                DictionaryOutput::Full,
            ],
            Self::Term => &[DictionaryOutput::ByCanonical, DictionaryOutput::ById],
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DictionaryCursor {
    kind: DictionaryKind,
    input_prefix: Vec<u8>,
    output_prefix: Vec<u8>,
    initialized: bool,
    last_canonical: Option<Vec<u8>>,
    last_value: Option<Vec<u8>>,
    pub next_id: u64,
    pub unique_records: u64,
    pub input_consumed: u64,
    pub output_records: u64,
    pub duplicates_collapsed: u64,
    pub complete: bool,
    pub waiting: bool,
}

impl DictionaryCursor {
    pub fn new(input_prefix: Vec<u8>, output_prefix: Vec<u8>, kind: DictionaryKind) -> Self {
        Self {
            kind,
            input_prefix,
            output_prefix,
            initialized: false,
            last_canonical: None,
            last_value: None,
            next_id: kind.first_id(),
            unique_records: 0,
            input_consumed: 0,
            output_records: 0,
            duplicates_collapsed: 0,
            complete: false,
            waiting: false,
        }
    }
    pub fn input_stream(&self) -> &[u8] {
        &self.input_prefix
    }
    pub fn output_stream(&self, output: DictionaryOutput) -> Result<Vec<u8>> {
        if !self.kind.outputs().contains(&output) {
            return Err(fail("output role does not belong to dictionary kind"));
        }
        let mut prefix = self.output_prefix.clone();
        prefix.extend_from_slice(b"/dictionary/");
        prefix.extend_from_slice(self.kind.tag());
        prefix.push(b'/');
        prefix.extend_from_slice(match output {
            DictionaryOutput::ByDigest => b"by-digest/",
            DictionaryOutput::ById => b"by-id/",
            DictionaryOutput::Full => b"full/",
            DictionaryOutput::ByCanonical => b"by-canonical/",
        });
        Ok(prefix)
    }
    pub fn digest_sort_required(&self) -> bool {
        self.kind != DictionaryKind::Term
    }
}

fn fail(message: &str) -> String {
    format!("rhx bulk dictionary: {message}")
}
fn increment(value: u64, amount: u64) -> Result<u64> {
    value
        .checked_add(amount)
        .ok_or_else(|| fail("physical allocator or progress count exhausted"))
}

/// Match the existing canonical codecs and physical caps; never narrow an exact
/// scientific revision to u64 merely because compact physical IDs are u64.
fn validate_record(kind: DictionaryKind, canonical: &[u8], value: &[u8]) -> Result<()> {
    let maximum = match kind {
        DictionaryKind::Owner => temporal_codec::MAX_OWNER_BYTES,
        DictionaryKind::Target => pages::MAX_VALUE_BYTES,
        DictionaryKind::Term => pages::MAX_KEY_BYTES,
    };
    if canonical.len() > maximum {
        return Err(fail("canonical identity exceeds existing format envelope"));
    }
    let parts = model::decode_key(canonical)?;
    if model::encode_key(&parts)? != canonical {
        return Err(fail("identity is not canonical encoded bytes"));
    }
    match kind {
        DictionaryKind::Owner => {
            if parts.len() != 1 || !parts[0].is_string() {
                return Err(fail("owner identity must be exactly one string"));
            }
            if value != temporal::owner_key_digest(canonical) {
                return Err(fail("owner full digest or hash domain differs"));
            }
        }
        DictionaryKind::Target => {
            if parts.len() != 6
                || parts[..5].iter().any(|part| !part.is_string())
                || !parts[5].is_number()
            {
                return Err(fail(
                    "target identity must contain five strings and an exact natural revision",
                ));
            }
            let digest: [u8; 32] = Sha256::digest(canonical).into();
            if value != digest {
                return Err(fail("target full digest differs"));
            }
        }
        DictionaryKind::Term => {
            if parts.iter().any(|part| !part.is_string()) {
                return Err(fail("term identity contains a non-string component"));
            }
            let expected = match (
                parts.first().and_then(serde_json::Value::as_str),
                parts.len(),
            ) {
                (Some("head"), 5) => 0,
                (Some("lexical"), 7) => 1,
                _ => return Err(fail("term kind or exact canonical shape differs")),
            };
            if value != [expected] {
                return Err(fail("term kind byte differs from canonical identity"));
            }
        }
    }
    Ok(())
}

fn emit<I: BulkIo + ?Sized>(
    io: &mut I,
    cursor: &DictionaryCursor,
    role: DictionaryOutput,
    key: Vec<u8>,
    value: Vec<u8>,
) -> Result<()> {
    let row = (key, value);
    pages::bulk_leaf_entry_bytes(&row)?;
    io.emit_stream(
        &cursor.output_stream(role)?,
        &row.0,
        &bulk_assembly::encode(&row)?,
    )
}

/// Consume at most one canonical record and emit its two or three fixed map
/// records. Queue emptiness yields until Core's explicit input-close marker.
/// The admitted caller owns fresh exclusive output stream custody; reading input
/// work cannot establish freshness of the separate SQL output queue.
pub fn step<I: BulkIo + ?Sized>(io: &mut I, cursor: &mut DictionaryCursor) -> Result<bool> {
    if cursor.complete {
        return Ok(true);
    }
    if io.canceled() {
        return Err(fail("canceled before work unit"));
    }
    if cursor.next_id != increment(cursor.kind.first_id(), cursor.unique_records)? {
        return Err(fail(
            "physical allocator differs from committed unique coverage",
        ));
    }
    cursor.waiting = false;
    if !cursor.initialized {
        if cursor.input_prefix.is_empty()
            || cursor.output_prefix.is_empty()
            || cursor.input_prefix.starts_with(&cursor.output_prefix)
            || cursor.output_prefix.starts_with(&cursor.input_prefix)
            || bulk_assembly::prefix_end(&cursor.input_prefix).is_none()
            || bulk_assembly::prefix_end(&cursor.output_prefix).is_none()
        {
            return Err(fail(
                "input/output namespaces must be finite, nonempty and disjoint",
            ));
        }
        if io.next_work(&cursor.output_prefix, None)?.is_some() {
            return Err(fail("output namespace is occupied by input work"));
        }
        cursor.initialized = true;
        return Ok(false);
    }
    let Some((key, value)) = io.next_work(&cursor.input_prefix, None)? else {
        if !io.stream_finished(&cursor.input_prefix)? {
            cursor.waiting = true;
            io.request_input(&cursor.input_prefix);
            return Ok(false);
        }
        for role in cursor.kind.outputs() {
            io.finish_stream(&cursor.output_stream(*role)?)?;
        }
        cursor.complete = true;
        return Ok(true);
    };
    let canonical = key
        .strip_prefix(cursor.input_prefix.as_slice())
        .ok_or_else(|| fail("input row escaped its canonical namespace"))?;
    validate_record(cursor.kind, canonical, &value)?;
    let input_consumed = increment(cursor.input_consumed, 1)?;
    if let Some(previous) = &cursor.last_canonical {
        if canonical < previous.as_slice() {
            return Err(fail("canonical input ordering regressed"));
        }
        if canonical == previous {
            if cursor.last_value.as_ref() != Some(&value) {
                return Err(fail("same canonical identity has unequal digest or kind"));
            }
            let duplicates = increment(cursor.duplicates_collapsed, 1)?;
            io.remove_work(&key)?;
            cursor.input_consumed = input_consumed;
            cursor.duplicates_collapsed = duplicates;
            return Ok(false);
        }
    }
    // Exhaustion is checked BEFORE output, allocation advancement or dequeue.
    let next_id = increment(cursor.next_id, 1)?;
    let unique_records = increment(cursor.unique_records, 1)?;
    let output_records = increment(cursor.output_records, cursor.kind.outputs().len() as u64)?;
    let id = cursor.next_id.to_be_bytes().to_vec();
    match cursor.kind {
        DictionaryKind::Owner | DictionaryKind::Target => {
            emit(
                io,
                cursor,
                DictionaryOutput::ByDigest,
                value.clone(),
                id.clone(),
            )?;
            emit(io, cursor, DictionaryOutput::ById, id, value.clone())?;
            emit(
                io,
                cursor,
                DictionaryOutput::Full,
                value.clone(),
                canonical.to_vec(),
            )?;
        }
        DictionaryKind::Term => {
            emit(
                io,
                cursor,
                DictionaryOutput::ByCanonical,
                canonical.to_vec(),
                id.clone(),
            )?;
            emit(io, cursor, DictionaryOutput::ById, id, canonical.to_vec())?;
        }
    }
    io.remove_work(&key)?;
    cursor.last_canonical = Some(canonical.to_vec());
    cursor.last_value = Some(value);
    cursor.next_id = next_id;
    cursor.unique_records = unique_records;
    cursor.input_consumed = input_consumed;
    cursor.output_records = output_records;
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::bulk_assembly::WorkRow;
    use serde_json::json;
    use std::collections::{BTreeMap, BTreeSet};

    #[derive(Clone, Default)]
    struct Memory {
        work: BTreeMap<Vec<u8>, Vec<u8>>,
        output: Vec<(Vec<u8>, Vec<u8>, Vec<u8>)>,
        input_closed: bool,
        output_closed: BTreeSet<Vec<u8>>,
        requested: bool,
        canceled: bool,
        allow_pages: bool,
        pages: BTreeMap<u64, Vec<u8>>,
        next_page: u64,
    }
    impl pages::PageIo for Memory {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            if !self.allow_pages {
                return Err(fail("unexpected page read during reduction"));
            }
            self.pages
                .get(&id)
                .cloned()
                .ok_or_else(|| fail("page absent"))
        }
        fn allocate(&mut self) -> Result<u64> {
            if !self.allow_pages {
                return Err(fail("unexpected allocation during reduction"));
            }
            self.next_page += 1;
            Ok(self.next_page)
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
            if !self.allow_pages {
                return Err(fail("unexpected page write during reduction"));
            }
            self.pages.insert(id, raw);
            Ok(())
        }
        fn retire(&mut self, id: u64) -> Result<()> {
            if !self.allow_pages {
                return Err(fail("unexpected retirement during reduction"));
            }
            self.pages
                .remove(&id)
                .ok_or_else(|| fail("retired page absent"))?;
            Ok(())
        }
    }
    impl BulkIo for Memory {
        fn get_work(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
            Ok(self.work.get(key).cloned())
        }
        fn put_work(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
            self.work.insert(key.to_vec(), value.to_vec());
            Ok(())
        }
        fn remove_work(&mut self, key: &[u8]) -> Result<()> {
            self.work
                .remove(key)
                .ok_or_else(|| fail("consumed row absent"))?;
            Ok(())
        }
        fn next_work(&mut self, prefix: &[u8], after: Option<&[u8]>) -> Result<Option<WorkRow>> {
            Ok(self
                .work
                .iter()
                .find(|(key, _)| {
                    key.starts_with(prefix) && after.is_none_or(|after| key.as_slice() > after)
                })
                .map(|(k, v)| (k.clone(), v.clone())))
        }
        fn prev_work(&mut self, prefix: &[u8], before: Option<&[u8]>) -> Result<Option<WorkRow>> {
            Ok(self
                .work
                .iter()
                .rev()
                .find(|(key, _)| {
                    key.starts_with(prefix) && before.is_none_or(|before| key.as_slice() < before)
                })
                .map(|(k, v)| (k.clone(), v.clone())))
        }
        fn stream_finished(&mut self, _: &[u8]) -> Result<bool> {
            Ok(self.input_closed)
        }
        fn finish_stream(&mut self, prefix: &[u8]) -> Result<()> {
            self.output_closed.insert(prefix.to_vec());
            Ok(())
        }
        fn emit_stream(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
            self.output
                .push((prefix.to_vec(), key.to_vec(), value.to_vec()));
            Ok(())
        }
        fn request_input(&mut self, _: &[u8]) {
            self.requested = true;
        }
        fn canceled(&self) -> bool {
            self.canceled
        }
    }
    fn cursor(kind: DictionaryKind) -> DictionaryCursor {
        DictionaryCursor::new(b"input/".to_vec(), b"output/".to_vec(), kind)
    }
    fn enqueue(io: &mut Memory, canonical: &[u8], value: &[u8]) {
        let mut key = b"input/".to_vec();
        key.extend_from_slice(canonical);
        assert!(io.work.insert(key, value.to_vec()).is_none());
    }
    fn reopen(cursor: &mut DictionaryCursor) {
        *cursor = bulk_assembly::decode(&bulk_assembly::encode(cursor).unwrap()).unwrap();
    }
    fn finish(io: &mut Memory, cursor: &mut DictionaryCursor) {
        for _ in 0..100 {
            let done = step(io, cursor).unwrap();
            reopen(cursor);
            if done {
                return;
            }
        }
        panic!("fixture did not finish");
    }
    fn rows(io: &Memory, prefix: &[u8]) -> Vec<pages::Entry> {
        io.output
            .iter()
            .filter(|(stream, _, _)| stream == prefix)
            .map(|(_, key, value)| {
                let row: pages::Entry = bulk_assembly::decode(value).unwrap();
                assert_eq!(&row.0, key);
                row
            })
            .collect()
    }

    // Small fixture-only sort; production uses the native external run owner.
    // Prove these exact reducer records feed the actual ordinary bulk builder.
    fn pack(io: &mut Memory, cursor: &DictionaryCursor, role: DictionaryOutput) -> pages::Root {
        let prefix = cursor.output_stream(role).unwrap();
        let mut input_rows = rows(io, &prefix);
        input_rows.sort_by(|a, b| a.0.cmp(&b.0));
        assert!(input_rows.windows(2).all(|p| p[0].0 < p[1].0));
        let mut input_prefix = b"pack-input/".to_vec();
        input_prefix.extend_from_slice(&prefix);
        let mut output_prefix = b"pack-output/".to_vec();
        output_prefix.extend_from_slice(&prefix);
        for row in input_rows {
            let mut key = input_prefix.clone();
            key.extend_from_slice(&row.0);
            assert!(
                io.work
                    .insert(key, bulk_assembly::encode(&row).unwrap())
                    .is_none()
            );
        }
        let mut builder = crate::ordinary_bulk::OrdinaryCursor::new(input_prefix, output_prefix);
        for _ in 0..100 {
            let done = crate::ordinary_bulk::step(io, &mut builder).unwrap();
            builder = bulk_assembly::decode(&bulk_assembly::encode(&builder).unwrap()).unwrap();
            if done {
                return builder.root.unwrap();
            }
        }
        panic!("small dictionary map did not finish");
    }

    #[test]
    fn emitted_maps_reopen_in_actual_compact_reader_and_accept_online_continuation() {
        use crate::{
            compact_dictionary::{CompactState, IdDictionary},
            temporal_codec::{OwnerId, ValueId},
        };
        let mut io = Memory::default();
        let a = model::encode_key(&[json!("a")]).unwrap();
        let z = model::encode_key(&[json!("z")]).unwrap();
        let mut owners = cursor(DictionaryKind::Owner);
        enqueue(&mut io, &a, &temporal::owner_key_digest(&a));
        enqueue(&mut io, &z, &temporal::owner_key_digest(&z));
        io.input_closed = true;
        finish(&mut io, &mut owners);
        let target = model::encode_key(&[
            json!("p"),
            json!("kind"),
            json!(""),
            json!(""),
            json!("a"),
            json!(1),
        ])
        .unwrap();
        let hash: [u8; 32] = Sha256::digest(&target).into();
        let mut targets = cursor(DictionaryKind::Target);
        enqueue(&mut io, &target, &hash);
        finish(&mut io, &mut targets);
        let head = model::encode_key(&[
            json!("head"),
            json!("p"),
            json!("kind"),
            json!(""),
            json!(""),
        ])
        .unwrap();
        let lexical = model::encode_key(&[
            json!("lexical"),
            json!("p"),
            json!("kind"),
            json!(""),
            json!(""),
            json!("content"),
            json!("x"),
        ])
        .unwrap();
        let mut terms = cursor(DictionaryKind::Term);
        enqueue(&mut io, &head, &[0]);
        enqueue(&mut io, &lexical, &[1]);
        finish(&mut io, &mut terms);
        assert!(io.pages.is_empty()); // Reduction never called PageIo.
        io.allow_pages = true;
        let mut state = CompactState::default();
        state.owners = IdDictionary {
            by_digest: Some(pack(&mut io, &owners, DictionaryOutput::ByDigest)),
            by_id: Some(pack(&mut io, &owners, DictionaryOutput::ById)),
            next_id: owners.next_id,
        };
        let owner_full = pack(&mut io, &owners, DictionaryOutput::Full);
        state.targets = IdDictionary {
            by_digest: Some(pack(&mut io, &targets, DictionaryOutput::ByDigest)),
            by_id: Some(pack(&mut io, &targets, DictionaryOutput::ById)),
            next_id: targets.next_id,
        };
        let target_full = pack(&mut io, &targets, DictionaryOutput::Full);
        let term_forward = pack(&mut io, &terms, DictionaryOutput::ByCanonical);
        state.terms_by_id = Some(pack(&mut io, &terms, DictionaryOutput::ById));
        state = bulk_assembly::decode(&bulk_assembly::encode(&state).unwrap()).unwrap();
        state.check().unwrap();
        assert_eq!(
            state
                .owner_bytes(&mut io, Some(&owner_full), OwnerId(2))
                .unwrap(),
            z
        );
        assert_eq!(
            state
                .value_id(&mut io, Some(&term_forward), 1, &hash)
                .unwrap(),
            ValueId(2)
        );
        assert_eq!(
            state
                .value_hash(
                    &mut io,
                    Some(&term_forward),
                    Some(&target_full),
                    1,
                    ValueId(2)
                )
                .unwrap(),
            hash
        );
        assert_eq!(
            state
                .value_id(&mut io, Some(&term_forward), 2, &[1; 32])
                .unwrap(),
            ValueId::PRESENCE
        );
        let middle = model::encode_key(&[json!("m")]).unwrap();
        let mh = temporal::owner_key_digest(&middle);
        state.owners.admit(&mut io, &[(&middle, mh)]).unwrap();
        let owner_full = pages::edit(
            &mut io,
            Some(&owner_full),
            &[pages::Change {
                key: mh.to_vec(),
                expected: None,
                new: Some(middle.clone()),
            }],
        )
        .unwrap();
        assert_eq!(state.owners.lookup(&mut io, &mh).unwrap(), 3);
        assert_eq!(
            state
                .owner_bytes(&mut io, owner_full.as_ref(), OwnerId(3))
                .unwrap(),
            middle
        );
        assert_eq!(
            state
                .owner_bytes(&mut io, owner_full.as_ref(), OwnerId(2))
                .unwrap(),
            z
        );
    }

    #[test]
    fn empty_closed_stream_preserves_allocator_and_closes_only_its_roles() {
        for kind in [
            DictionaryKind::Owner,
            DictionaryKind::Target,
            DictionaryKind::Term,
        ] {
            let mut io = Memory::default();
            io.input_closed = true;
            let mut cursor = cursor(kind);
            finish(&mut io, &mut cursor);
            assert_eq!(cursor.next_id, kind.first_id());
            assert_eq!(cursor.unique_records, 0);
            assert_eq!(cursor.output_records, 0);
            assert!(io.output.is_empty());
            assert_eq!(io.output_closed.len(), kind.outputs().len());
        }
    }

    #[test]
    fn owner_ids_follow_canonical_order_preserve_full_hashes_and_resume_duplicates() {
        let mut io = Memory::default();
        let mut cursor = cursor(DictionaryKind::Owner);
        assert!(!step(&mut io, &mut cursor).unwrap());
        let a = model::encode_key(&[json!("a")]).unwrap();
        let z = model::encode_key(&[json!("z")]).unwrap();
        let ah = temporal::owner_key_digest(&a);
        let zh = temporal::owner_key_digest(&z);
        for (raw, hash) in [(&a, ah), (&a, ah), (&z, zh)] {
            enqueue(&mut io, raw, &hash);
            assert!(!step(&mut io, &mut cursor).unwrap());
            reopen(&mut cursor);
            assert!(io.work.is_empty());
        }
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert!(cursor.waiting && io.requested);
        io.input_closed = true;
        finish(&mut io, &mut cursor);
        assert_eq!(
            (
                cursor.next_id,
                cursor.unique_records,
                cursor.input_consumed,
                cursor.output_records,
                cursor.duplicates_collapsed
            ),
            (3, 2, 3, 6, 1)
        );
        assert_eq!(
            rows(&io, &cursor.output_stream(DictionaryOutput::ById).unwrap()),
            vec![
                (1u64.to_be_bytes().to_vec(), ah.to_vec()),
                (2u64.to_be_bytes().to_vec(), zh.to_vec())
            ]
        );
        assert_eq!(
            rows(&io, &cursor.output_stream(DictionaryOutput::Full).unwrap()),
            vec![(ah.to_vec(), a), (zh.to_vec(), z)]
        );
        assert!(cursor.digest_sort_required());
        assert_eq!(io.output_closed.len(), 3);
    }

    #[test]
    fn target_reserved_ids_and_arbitrary_natural_revision_are_preserved() {
        let mut io = Memory::default();
        let mut cursor = cursor(DictionaryKind::Target);
        let revision: serde_json::Value =
            serde_json::from_str("18446744073709551616000000000000000001").unwrap();
        let raw = model::encode_key(&[
            json!("p"),
            json!("evidence"),
            json!(""),
            json!(""),
            json!("x"),
            revision,
        ])
        .unwrap();
        let hash: [u8; 32] = Sha256::digest(&raw).into();
        enqueue(&mut io, &raw, &hash);
        io.input_closed = true;
        finish(&mut io, &mut cursor);
        assert_eq!(cursor.next_id, 3);
        assert_eq!(
            rows(
                &io,
                &cursor.output_stream(DictionaryOutput::ByDigest).unwrap()
            ),
            vec![(hash.to_vec(), 2u64.to_be_bytes().to_vec())]
        );
        assert_eq!(
            rows(&io, &cursor.output_stream(DictionaryOutput::Full).unwrap()),
            vec![(hash.to_vec(), raw)]
        );
    }

    #[test]
    fn terms_emit_matching_forward_and_reverse_records() {
        let mut io = Memory::default();
        let mut cursor = cursor(DictionaryKind::Term);
        let head = model::encode_key(&[
            json!("head"),
            json!("p"),
            json!("kind"),
            json!(""),
            json!(""),
        ])
        .unwrap();
        let lexical = model::encode_key(&[
            json!("lexical"),
            json!("p"),
            json!("kind"),
            json!(""),
            json!(""),
            json!("content"),
            json!("x"),
        ])
        .unwrap();
        enqueue(&mut io, &head, &[0]);
        enqueue(&mut io, &lexical, &[1]);
        io.input_closed = true;
        finish(&mut io, &mut cursor);
        assert_eq!(
            rows(
                &io,
                &cursor.output_stream(DictionaryOutput::ByCanonical).unwrap()
            ),
            vec![
                (head.clone(), 1u64.to_be_bytes().to_vec()),
                (lexical.clone(), 2u64.to_be_bytes().to_vec())
            ]
        );
        assert_eq!(
            rows(&io, &cursor.output_stream(DictionaryOutput::ById).unwrap()),
            vec![
                (1u64.to_be_bytes().to_vec(), head),
                (2u64.to_be_bytes().to_vec(), lexical)
            ]
        );
        assert_eq!(cursor.next_id, 3);
        assert!(!cursor.digest_sort_required());
        assert_eq!(io.output_closed.len(), 2);
    }

    #[test]
    fn rejects_wrong_domains_shapes_kinds_and_order_without_outputs() {
        let owner = model::encode_key(&[json!("owner")]).unwrap();
        let plain: [u8; 32] = Sha256::digest(&owner).into();
        assert!(validate_record(DictionaryKind::Owner, &owner, &plain).is_err());
        assert!(validate_record(DictionaryKind::Owner, &owner, &[0; 31]).is_err());
        let target = model::encode_key(&[
            json!("p"),
            json!("k"),
            json!(""),
            json!(""),
            json!("id"),
            json!("1"),
        ])
        .unwrap();
        assert!(
            validate_record(DictionaryKind::Target, &target, &Sha256::digest(&target)).is_err()
        );
        let term =
            model::encode_key(&[json!("head"), json!("p"), json!("k"), json!(""), json!("")])
                .unwrap();
        assert!(validate_record(DictionaryKind::Term, &term, &[1]).is_err());
        let mut io = Memory::default();
        let mut cursor = cursor(DictionaryKind::Owner);
        step(&mut io, &mut cursor).unwrap();
        enqueue(&mut io, &owner, &temporal::owner_key_digest(&owner));
        step(&mut io, &mut cursor).unwrap();
        let earlier = model::encode_key(&[json!("a")]).unwrap();
        enqueue(&mut io, &earlier, &temporal::owner_key_digest(&earlier));
        let before = io.output.len();
        assert!(step(&mut io, &mut cursor).is_err());
        assert_eq!(io.output.len(), before);
    }

    #[test]
    fn exhaustion_and_cancellation_happen_before_effects() {
        let mut io = Memory::default();
        let mut cursor = cursor(DictionaryKind::Owner);
        step(&mut io, &mut cursor).unwrap();
        cursor.next_id = u64::MAX;
        cursor.unique_records = u64::MAX - 1;
        let raw = model::encode_key(&[json!("last")]).unwrap();
        enqueue(&mut io, &raw, &temporal::owner_key_digest(&raw));
        let saved = io.work.clone();
        assert!(step(&mut io, &mut cursor).is_err());
        assert_eq!(io.work, saved);
        assert!(io.output.is_empty());
        io.canceled = true;
        let saved = bulk_assembly::encode(&cursor).unwrap();
        assert!(step(&mut io, &mut cursor).is_err());
        assert_eq!(bulk_assembly::encode(&cursor).unwrap(), saved);
    }

    #[test]
    fn retained_owner_and_target_envelopes_are_not_narrowed_to_ordinary_key_size() {
        let owner =
            model::encode_key(&[json!("o".repeat(temporal_codec::MAX_OWNER_BYTES - 3))]).unwrap();
        assert_eq!(owner.len(), temporal_codec::MAX_OWNER_BYTES);
        validate_record(
            DictionaryKind::Owner,
            &owner,
            &temporal::owner_key_digest(&owner),
        )
        .unwrap();
        let target = model::encode_key(&[
            json!("p".repeat(300_000)),
            json!("kind"),
            json!(""),
            json!(""),
            json!("id"),
            json!(1),
        ])
        .unwrap();
        assert!(target.len() > 256 * 1024);
        validate_record(DictionaryKind::Target, &target, &Sha256::digest(&target)).unwrap();
        let mut io = Memory::default();
        let mut cursor = cursor(DictionaryKind::Target);
        enqueue(&mut io, &target, &Sha256::digest(&target));
        io.input_closed = true;
        finish(&mut io, &mut cursor);
        assert_eq!(
            rows(&io, &cursor.output_stream(DictionaryOutput::Full).unwrap())[0].1,
            target
        );
    }
}
