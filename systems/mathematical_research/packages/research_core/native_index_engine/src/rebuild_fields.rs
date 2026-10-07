//! Resumable reduction of bounded prepared frames into immutable native fields.
//!
//! Core owns admitted raw source/digest and request-to-result authentication. It
//! commits output blocks, consumed work, and this cursor in ONE transaction. Each
//! FieldIo uses an exclusive field scope for work/output/EOF (GRAMS and FACTS are
//! field-local names). On
//! error it rolls back and discards the mutated in-memory cursor. Nothing here
//! publishes a serving root, runs an audit/comparison, or deletes retained data.
use crate::bulk_assembly::{BulkIo, Result};
use crate::bulk_frame::Binding;
use crate::bulk_prepare::{FoldCursor, PreparedChunk};
use crate::native_blocks::{self as blocks, BlockIo, FieldManifest, TreeRef};
use crate::native_fields::{self as fields, GramBuilder, TextBuilder, TextSummary};
use serde::{Deserialize, Serialize};
use std::sync::Arc;

pub const GRAMS: &[u8] = b"grams/";
pub const FACTS: &[u8] = b"facts/";
const PROFILE: &str = "rhx-prepared-field-reduction-v1";

fn fail(reason: &str) -> String {
    format!("field reduction: {reason}")
}
fn add(a: u64, b: u64) -> Result<u64> {
    a.checked_add(b).ok_or_else(|| fail("counter overflow"))
}
fn occurrence_count(scalars: u64) -> Result<u64> {
    add(
        add(scalars, scalars.saturating_sub(1))?,
        scalars.saturating_sub(2),
    )
}

/// Exactly one decoded bounded frame may be cached by the callback adapter.
/// The cache must be transaction-local and keyed by the complete work key and
/// binding. Validate RHXBLK01 kind 2, checksum, payload envelope and the admitted
/// original request digest before returning it. A cached value is not authority
/// to reuse the frame after rollback, input replacement, or another build.
#[derive(Clone)]
pub struct PreparedFrame {
    pub checksum: [u8; 32],
    pub chunk: Arc<PreparedChunk>,
}
pub trait FieldIo: BulkIo + BlockIo {
    fn prepared(&mut self, key: &[u8], binding: &Binding) -> Result<Option<PreparedFrame>>;
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FieldBinding {
    pub source: u64,
    pub field: u32,
    pub raw_bytes: u64,
    pub raw_digest: [u8; 32],
    pub build: [u8; 32],
    pub casefold: [u8; 32],
}
impl FieldBinding {
    pub fn frames(&self) -> Binding {
        Binding {
            build: self.build,
            casefold: self.casefold,
        }
    }
    pub fn input_prefix(&self) -> Vec<u8> {
        let mut key = b"prepared/".to_vec();
        key.extend_from_slice(&self.source.to_be_bytes());
        key.extend_from_slice(&self.field.to_be_bytes());
        key
    }
    pub fn input_key(&self, segment: u64) -> Vec<u8> {
        let mut key = self.input_prefix();
        key.extend_from_slice(&segment.to_be_bytes());
        key
    }
}

// FoldCursor's wire owner deliberately has no serde dependency. Preserve its
// exact five fields, without changing the frame codec or reconstructing a suffix
// from byte offsets (raw_bytes already includes pending UTF-8 bytes).
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct FoldState {
    raw_bytes: u64,
    folded_scalars: u64,
    tail: Vec<char>,
    pending: Vec<u8>,
    finished: bool,
}
impl FoldState {
    fn cursor(&self) -> FoldCursor {
        FoldCursor {
            raw_bytes: self.raw_bytes,
            folded_scalars: self.folded_scalars,
            tail: self.tail.clone(),
            pending: self.pending.clone(),
            finished: self.finished,
        }
    }
    fn from_cursor(cursor: &FoldCursor) -> Self {
        Self {
            raw_bytes: cursor.raw_bytes,
            folded_scalars: cursor.folded_scalars,
            tail: cursor.tail.clone(),
            pending: cursor.pending.clone(),
            finished: cursor.finished,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Phase {
    Prepared,
    PreparedEof,
    FinishText,
    Grams,
    FinishGrams,
    Manifest,
    Done,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct PartialFrame {
    checksum: [u8; 32],
    text_byte: usize,
    gram_index: usize,
    gram_byte: usize,
    gram_scalar: u64,
    gram_width: u8,
    gram_tail: Vec<char>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Cursor {
    profile: String,
    pub binding: FieldBinding,
    pub phase: Phase,
    pub next_segment: u64,
    folded: FoldState,
    completed_text_bytes: u64,
    partial: Option<PartialFrame>,
    text: TextBuilder,
    text_summary: Option<TextSummary>,
    grams: GramBuilder,
    gram_root: Option<TreeRef>,
    after_gram: Option<Vec<u8>>,
    last_gram: Option<String>,
    pub emitted_grams: u64,
    pub consumed_grams: u64,
    pub unique_facts: u64,
    pub root: Option<String>,
    pub waiting: bool,
}

pub fn new(binding: FieldBinding) -> Result<Cursor> {
    Ok(Cursor {
        profile: PROFILE.into(),
        binding,
        phase: Phase::Prepared,
        next_segment: 0,
        folded: FoldState::default(),
        completed_text_bytes: 0,
        partial: None,
        text: TextBuilder::default(),
        text_summary: None,
        grams: GramBuilder::default(),
        gram_root: None,
        after_gram: None,
        last_gram: None,
        emitted_grams: 0,
        consumed_grams: 0,
        unique_facts: 0,
        root: None,
        waiting: false,
    })
}

impl Cursor {
    /// Numeric progress only. The raw digest is an admitted source binding, not
    /// a claim that a kind-2 frame independently authenticates the original text.
    pub fn progress(&self) -> serde_json::Value {
        let (characters, text_bytes) = self
            .text_summary
            .as_ref()
            .map(|s| (s.characters, s.utf8_bytes))
            .unwrap_or_else(|| self.text.offsets());
        serde_json::json!({"phase":self.phase,"source":self.binding.source,"field":self.binding.field,
            "next_segment":self.next_segment,"raw_bytes_completed":self.folded.raw_bytes,
            "raw_bytes_total":self.binding.raw_bytes,"text_bytes":text_bytes,"characters":characters,
            "frame_text_bytes":self.partial.as_ref().map(|p|p.text_byte),
            "frame_grams":self.partial.as_ref().map(|p|p.gram_index),
            "grams_emitted":self.emitted_grams,"grams_consumed":self.consumed_grams,
            "unique_facts":self.unique_facts,"root":self.root,"waiting":self.waiting})
    }
}

/// Authenticate bounded packing frontiers once after loading a durable cursor,
/// not once per record within a callback. Caller admission also checks the exact
/// enclosing scope/build identity. This does not replace independent field audit.
pub fn validate<I: FieldIo + ?Sized>(
    io: &mut I,
    cursor: &Cursor,
    expected: &FieldBinding,
) -> Result<()> {
    if &cursor.binding != expected
        || cursor.profile != PROFILE
        || cursor.folded.raw_bytes > expected.raw_bytes
        || cursor.consumed_grams > cursor.emitted_grams
        || cursor.unique_facts > cursor.consumed_grams
        || (cursor.phase == Phase::Done) != cursor.root.is_some()
        || (cursor.partial.is_some() && cursor.phase != Phase::Prepared)
    {
        return Err(fail("checkpoint binding or counters differ"));
    }
    cursor.folded.cursor().validate()?;
    if !matches!(cursor.phase, Phase::Prepared | Phase::PreparedEof) {
        prepared_complete(io, cursor)?;
    }
    if matches!(
        cursor.phase,
        Phase::FinishGrams | Phase::Manifest | Phase::Done
    ) {
        grams_complete(io)?;
    }
    if cursor.emitted_grams
        != add(
            occurrence_count(cursor.folded.folded_scalars)?,
            cursor.partial.as_ref().map_or(0, |p| p.gram_index as u64),
        )?
    {
        return Err(fail("emitted gram count differs from consumed frames"));
    }
    match (&cursor.after_gram, &cursor.last_gram) {
        (None, None) if cursor.consumed_grams == 0 && cursor.unique_facts == 0 => (),
        (Some(key), Some(gram)) if cursor.consumed_grams > 0 && cursor.unique_facts > 0 => {
            if !key.starts_with(GRAMS) || blocks::decode_gram(&key[GRAMS.len()..])?.0 != *gram {
                return Err(fail("gram/fact resume boundary differs"));
            }
        }
        _ => return Err(fail("gram/fact resume counters differ")),
    }
    let (count, boundary) = cursor.grams.checkpoint_boundary();
    if count != cursor.consumed_grams
        || boundary.as_deref() != cursor.after_gram.as_deref().map(|key| &key[GRAMS.len()..])
    {
        return Err(fail("gram builder boundary differs from reducer cursor"));
    }
    match cursor.phase {
        Phase::Prepared | Phase::PreparedEof | Phase::FinishText => {
            if cursor.text_summary.is_some() {
                return Err(fail("premature text summary"));
            }
            cursor.text.validate(io)?;
        }
        _ => {
            let summary = cursor
                .text_summary
                .as_ref()
                .ok_or_else(|| fail("text summary absent"))?;
            if summary.characters != cursor.folded.folded_scalars
                || summary.utf8_bytes != cursor.completed_text_bytes
                || !cursor.folded.finished
                || cursor.folded.raw_bytes != expected.raw_bytes
            {
                return Err(fail("finished text counters differ"));
            }
        }
    }
    if matches!(
        cursor.phase,
        Phase::Prepared
            | Phase::PreparedEof
            | Phase::FinishText
            | Phase::Grams
            | Phase::FinishGrams
    ) {
        cursor.grams.validate(io)?;
    }
    if let Some(partial) = &cursor.partial {
        let frame = io
            .prepared(&expected.input_key(cursor.next_segment), &expected.frames())?
            .ok_or_else(|| fail("partial frame absent"))?;
        checked_frame(cursor, &frame)?;
        if partial.checksum != frame.checksum {
            return Err(fail("partial frame checksum differs"));
        }
    } else if matches!(
        cursor.phase,
        Phase::Prepared | Phase::PreparedEof | Phase::FinishText
    ) && cursor.text.offsets()
        != (cursor.folded.folded_scalars, cursor.completed_text_bytes)
    {
        return Err(fail("text frontier differs from completed frames"));
    }
    if let Some(root) = &cursor.root {
        let raw = io.read_block(root)?;
        if crate::model::digest(&raw) != *root {
            return Err(fail("field manifest hash differs"));
        }
        let manifest: FieldManifest = crate::bulk_assembly::decode(&raw)?;
        manifest.check()?;
        let expected = fields::assemble(
            cursor.text_summary.clone().unwrap(),
            cursor.gram_root.clone(),
        )?;
        if crate::bulk_assembly::encode(&manifest)? != crate::bulk_assembly::encode(&expected)? {
            return Err(fail("field manifest differs from completed cursor"));
        }
    }
    Ok(())
}

fn checked_frame(cursor: &Cursor, frame: &PreparedFrame) -> Result<()> {
    let chunk = &frame.chunk;
    chunk.next.validate()?;
    if chunk.source != cursor.binding.source
        || chunk.field != cursor.binding.field
        || chunk.segment != cursor.next_segment
        || cursor.folded.finished
        || chunk.next.raw_bytes < cursor.folded.raw_bytes
        || chunk.next.raw_bytes > cursor.binding.raw_bytes
        || (chunk.next.finished && chunk.next.raw_bytes != cursor.binding.raw_bytes)
        || add(
            cursor.folded.folded_scalars,
            chunk.folded_utf8.chars().count() as u64,
        )? != chunk.next.folded_scalars
    {
        return Err(fail("prepared frame continuity differs"));
    }
    if let Some(partial) = &cursor.partial {
        if partial.checksum != frame.checksum
            || partial.text_byte > chunk.folded_utf8.len()
            || !chunk.folded_utf8.is_char_boundary(partial.text_byte)
            || partial.gram_index > chunk.grams.len()
            || partial.gram_byte > chunk.folded_utf8.len()
            || !chunk.folded_utf8.is_char_boundary(partial.gram_byte)
            || !(1..=3).contains(&partial.gram_width)
            || partial.gram_tail.len() > 2
            || add(
                cursor.folded.folded_scalars,
                chunk.folded_utf8[..partial.gram_byte].chars().count() as u64,
            )? != partial.gram_scalar
            || add(
                cursor.folded.folded_scalars,
                chunk.folded_utf8[..partial.text_byte].chars().count() as u64,
            )? != cursor.text.offsets().0
            || add(cursor.completed_text_bytes, partial.text_byte as u64)?
                != cursor.text.offsets().1
            || (partial.gram_index != 0 && partial.text_byte != chunk.folded_utf8.len())
        {
            return Err(fail("partial frame cursor differs"));
        }
        let mut expected_tail = cursor.folded.tail.clone();
        for ch in chunk.folded_utf8[..partial.gram_byte]
            .chars()
            .rev()
            .take(2)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
        {
            if expected_tail.len() == 2 {
                expected_tail.remove(0);
            }
            expected_tail.push(ch);
        }
        let expected_index = occurrence_count(partial.gram_scalar)?
            .checked_sub(occurrence_count(cursor.folded.folded_scalars)?)
            .and_then(|n| n.checked_add(partial.gram_width as u64 - 1))
            .ok_or_else(|| fail("partial gram count overflow"))?;
        if partial.gram_tail != expected_tail
            || partial.gram_width as usize > expected_tail.len() + 1
            || expected_index != partial.gram_index as u64
            || (partial.gram_byte == chunk.folded_utf8.len() && partial.gram_width != 1)
        {
            return Err(fail("partial gram frontier differs"));
        }
    }
    Ok(())
}

fn wait<I: FieldIo + ?Sized>(io: &mut I, cursor: &mut Cursor, prefix: &[u8]) -> Result<bool> {
    cursor.waiting = true;
    io.request_input(prefix);
    Ok(false)
}
fn prepared_complete<I: FieldIo + ?Sized>(io: &mut I, cursor: &Cursor) -> Result<()> {
    let prefix = cursor.binding.input_prefix();
    if !cursor.folded.finished
        || cursor.folded.raw_bytes != cursor.binding.raw_bytes
        || cursor.partial.is_some()
        || !io.stream_finished(&prefix)?
        || io.next_work(&prefix, None)?.is_some()
    {
        return Err(fail("prepared stream completion not established"));
    }
    Ok(())
}
fn grams_complete<I: FieldIo + ?Sized>(io: &mut I) -> Result<()> {
    if !io.stream_finished(GRAMS)? || io.next_work(GRAMS, None)?.is_some() {
        return Err(fail("gram stream completion not established"));
    }
    Ok(())
}

/// One bounded text append, one gram, one frame transition or bounded frontier
/// finalization. The caller's budget checks signals between these units.
pub fn step<I: FieldIo + ?Sized>(io: &mut I, cursor: &mut Cursor) -> Result<bool> {
    if io.canceled() {
        return Ok(false);
    }
    if cursor.profile != PROFILE {
        return Err(fail("checkpoint profile differs"));
    }
    cursor.waiting = false;
    match cursor.phase {
        Phase::Prepared => {
            let key = cursor.binding.input_key(cursor.next_segment);
            let prefix = cursor.binding.input_prefix();
            let Some(frame) = io.prepared(&key, &cursor.binding.frames())? else {
                if io.stream_finished(&prefix)? {
                    return Err(fail("prepared stream ended before final frame"));
                }
                return wait(io, cursor, &prefix);
            };
            let chunk = &frame.chunk;
            if cursor.partial.is_none() {
                checked_frame(cursor, &frame)?;
                cursor.partial = Some(PartialFrame {
                    checksum: frame.checksum,
                    text_byte: 0,
                    gram_index: 0,
                    gram_byte: 0,
                    gram_scalar: cursor.folded.folded_scalars,
                    gram_width: 1,
                    gram_tail: cursor.folded.tail.clone(),
                });
            } else if cursor.partial.as_ref().unwrap().checksum != frame.checksum {
                return Err(fail("partial frame checksum differs"));
            }
            let partial = cursor.partial.as_mut().unwrap();
            if partial.text_byte < chunk.folded_utf8.len() {
                let mut end =
                    (partial.text_byte + blocks::CHUNK_BYTES).min(chunk.folded_utf8.len());
                while !chunk.folded_utf8.is_char_boundary(end) {
                    end -= 1;
                }
                let (scalar, byte) = cursor.text.offsets();
                cursor
                    .text
                    .append(io, scalar, byte, &chunk.folded_utf8[partial.text_byte..end])?;
                partial.text_byte = end;
                return Ok(false);
            }
            if partial.gram_byte < chunk.folded_utf8.len() {
                let ch = chunk.folded_utf8[partial.gram_byte..]
                    .chars()
                    .next()
                    .unwrap();
                let width = partial.gram_width as usize;
                if width > partial.gram_tail.len() + 1 {
                    return Err(fail("partial gram width differs"));
                }
                let mut scalars = ['\0'; 3];
                let prior = width - 1;
                scalars[..prior]
                    .copy_from_slice(&partial.gram_tail[partial.gram_tail.len() - prior..]);
                scalars[prior] = ch;
                let start = partial
                    .gram_scalar
                    .checked_sub(prior as u64)
                    .ok_or_else(|| fail("gram position underflow"))?;
                let actual = chunk
                    .grams
                    .get(partial.gram_index)
                    .ok_or_else(|| fail("prepared gram missing"))?;
                if actual.width as usize != width
                    || actual.scalars != scalars
                    || actual.start != start
                {
                    return Err(fail("prepared gram disagrees with folded text"));
                }
                let gram: String = scalars[..width].iter().collect();
                io.emit_stream(
                    GRAMS,
                    &blocks::gram_key(&gram, if width < 3 { 0 } else { start })?,
                    &[],
                )?;
                cursor.emitted_grams = add(cursor.emitted_grams, 1)?;
                partial.gram_index += 1;
                if width == (partial.gram_tail.len() + 1).min(3) {
                    if partial.gram_tail.len() == 2 {
                        partial.gram_tail.remove(0);
                    }
                    partial.gram_tail.push(ch);
                    partial.gram_byte += ch.len_utf8();
                    partial.gram_scalar = add(partial.gram_scalar, 1)?;
                    partial.gram_width = 1;
                } else {
                    partial.gram_width += 1;
                }
                return Ok(false);
            }
            if partial.gram_index != chunk.grams.len()
                || partial.gram_tail != chunk.next.tail
                || partial.gram_scalar != chunk.next.folded_scalars
            {
                return Err(fail("prepared frame completion differs"));
            }
            io.remove_work(&key)?;
            cursor.folded = FoldState::from_cursor(&chunk.next);
            cursor.completed_text_bytes = cursor.text.offsets().1;
            cursor.next_segment = add(cursor.next_segment, 1)?;
            cursor.partial = None;
            if cursor.folded.finished {
                cursor.phase = Phase::PreparedEof;
            }
        }
        Phase::PreparedEof => {
            let prefix = cursor.binding.input_prefix();
            if io.next_work(&prefix, None)?.is_some() {
                return Err(fail("unexpected prepared frame after completion"));
            }
            if !io.stream_finished(&prefix)? {
                return wait(io, cursor, &prefix);
            }
            if !cursor.folded.finished || cursor.folded.raw_bytes != cursor.binding.raw_bytes {
                return Err(fail("prepared completion totals differ"));
            }
            io.finish_stream(GRAMS)?;
            cursor.phase = Phase::FinishText;
        }
        Phase::FinishText => {
            prepared_complete(io, cursor)?;
            cursor.text_summary = Some(cursor.text.finish(io)?);
            cursor.phase = Phase::Grams;
        }
        Phase::Grams => {
            let Some((key, value)) = io.next_work(GRAMS, None)? else {
                if !io.stream_finished(GRAMS)? {
                    return wait(io, cursor, GRAMS);
                }
                cursor.phase = Phase::FinishGrams;
                return Ok(false);
            };
            if !key.starts_with(GRAMS)
                || !value.is_empty()
                || cursor
                    .after_gram
                    .as_ref()
                    .is_some_and(|prior| prior >= &key)
            {
                return Err(fail("gram stream order or envelope differs"));
            }
            let (gram, position) = blocks::decode_gram(&key[GRAMS.len()..])?;
            let width = gram.chars().count() as u64;
            let characters = cursor
                .text_summary
                .as_ref()
                .ok_or_else(|| fail("text summary absent"))?
                .characters;
            if (width < 3 && position != 0)
                || add(position, width)? > characters
                || cursor.consumed_grams >= cursor.emitted_grams
            {
                return Err(fail("gram record exceeds constructed text"));
            }
            if cursor.last_gram.as_ref() != Some(&gram) {
                let mut fact = cursor.binding.source.to_be_bytes().to_vec();
                fact.extend_from_slice(&cursor.binding.field.to_be_bytes());
                fact.extend_from_slice(&crate::model::encode_key(&[serde_json::Value::String(
                    gram.clone(),
                )])?);
                io.emit_stream(FACTS, &fact, &[])?;
                cursor.unique_facts = add(cursor.unique_facts, 1)?;
            }
            cursor.grams.push(io, &gram, position)?;
            io.remove_work(&key)?;
            cursor.consumed_grams = add(cursor.consumed_grams, 1)?;
            cursor.after_gram = Some(key);
            cursor.last_gram = Some(gram);
        }
        Phase::FinishGrams => {
            grams_complete(io)?;
            cursor.gram_root = cursor.grams.finish(io)?;
            cursor.phase = Phase::Manifest;
        }
        Phase::Manifest => {
            prepared_complete(io, cursor)?;
            grams_complete(io)?;
            let manifest = fields::assemble(
                cursor
                    .text_summary
                    .clone()
                    .ok_or_else(|| fail("text summary absent"))?,
                cursor.gram_root.clone(),
            )?;
            let raw = crate::bulk_assembly::encode(&manifest)?;
            let expected = crate::model::digest(&raw);
            let root = io.write_block(&raw)?;
            if root != expected {
                return Err(fail("manifest block identity differs"));
            }
            io.finish_stream(FACTS)?;
            cursor.root = Some(root);
            cursor.phase = Phase::Done;
            return Ok(true);
        }
        Phase::Done => return Ok(true),
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::bulk_prepare::{PrepareJob, prepare_chunk};
    use crate::model::Folder;
    use sha2::{Digest, Sha256};
    use std::collections::{BTreeMap, BTreeSet};
    use std::sync::atomic::AtomicBool;

    #[derive(Default)]
    struct Memory {
        work: BTreeMap<Vec<u8>, Vec<u8>>,
        blocks: BTreeMap<String, Vec<u8>>,
        output: BTreeMap<Vec<u8>, Vec<(Vec<u8>, Vec<u8>)>>,
        input_closed: BTreeSet<Vec<u8>>,
        output_closed: BTreeSet<Vec<u8>>,
        cache: Option<(Vec<u8>, Binding, PreparedFrame)>,
        canceled: bool,
        requested: Option<Vec<u8>>,
    }
    impl crate::pages::PageIo for Memory {
        fn get(&mut self, _: u64) -> Result<Vec<u8>> {
            Err("unexpected page access".into())
        }
        fn allocate(&mut self) -> Result<u64> {
            Err("unexpected page allocation".into())
        }
        fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> {
            Err("unexpected page write".into())
        }
        fn retire(&mut self, _: u64) -> Result<()> {
            Err("unexpected page retirement".into())
        }
    }
    impl BlockIo for Memory {
        fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
            self.blocks
                .get(digest)
                .cloned()
                .ok_or_else(|| "missing block".into())
        }
        fn write_block(&mut self, bytes: &[u8]) -> Result<String> {
            let digest = crate::model::digest(bytes);
            self.blocks.insert(digest.clone(), bytes.to_vec());
            Ok(digest)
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
                .ok_or_else(|| fail("consumed work absent"))?;
            if self.cache.as_ref().is_some_and(|c| c.0 == key) {
                self.cache = None;
            }
            Ok(())
        }
        fn next_work(
            &mut self,
            prefix: &[u8],
            after: Option<&[u8]>,
        ) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
            Ok(self
                .work
                .iter()
                .find(|(key, _)| {
                    key.starts_with(prefix) && after.is_none_or(|a| key.as_slice() > a)
                })
                .map(|(k, v)| (k.clone(), v.clone())))
        }
        fn prev_work(
            &mut self,
            prefix: &[u8],
            before: Option<&[u8]>,
        ) -> Result<Option<(Vec<u8>, Vec<u8>)>> {
            Ok(self
                .work
                .iter()
                .rev()
                .find(|(key, _)| {
                    key.starts_with(prefix) && before.is_none_or(|b| key.as_slice() < b)
                })
                .map(|(k, v)| (k.clone(), v.clone())))
        }
        fn stream_finished(&mut self, prefix: &[u8]) -> Result<bool> {
            Ok(self.input_closed.contains(prefix))
        }
        fn emit_stream(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
            if self.output_closed.contains(prefix) {
                return Err(fail("output is closed"));
            }
            self.output
                .entry(prefix.to_vec())
                .or_default()
                .push((key.to_vec(), value.to_vec()));
            Ok(())
        }
        fn finish_stream(&mut self, prefix: &[u8]) -> Result<()> {
            self.output_closed.insert(prefix.to_vec());
            Ok(())
        }
        fn request_input(&mut self, prefix: &[u8]) {
            self.requested = Some(prefix.to_vec());
        }
        fn canceled(&self) -> bool {
            self.canceled
        }
    }
    impl FieldIo for Memory {
        fn prepared(&mut self, key: &[u8], binding: &Binding) -> Result<Option<PreparedFrame>> {
            if let Some((prior, expected, frame)) = &self.cache {
                if prior == key && expected == binding {
                    return Ok(Some(frame.clone()));
                }
            }
            let Some(raw) = self.work.get(key) else {
                return Ok(None);
            };
            let frame = crate::bulk_frame::decode_frame(
                raw,
                binding,
                crate::bulk_assembly::MAX_WORK_VALUE,
            )?;
            let decoded = PreparedFrame {
                checksum: frame.checksum,
                chunk: Arc::new(crate::bulk_frame::decode_prepared(&frame)?),
            };
            self.cache = Some((key.to_vec(), *binding, decoded.clone()));
            Ok(Some(decoded))
        }
    }
    impl Memory {
        // Fixture substitute for Core's disk-backed RequireIdentical merge.
        fn merge_grams(&mut self) {
            assert!(self.output_closed.contains(GRAMS));
            for (key, value) in self.output.remove(GRAMS).unwrap_or_default() {
                let full = [GRAMS, key.as_slice()].concat();
                if let Some(old) = self.work.insert(full, value.clone()) {
                    assert_eq!(old, value);
                }
            }
            self.input_closed.insert(GRAMS.to_vec());
        }
    }
    fn folder() -> Folder {
        Folder::from_config(serde_json::json!({"unicode_version":"reduction-fixture","mappings":[[223,"ss"],[88,""]]})).unwrap()
    }
    fn setup(raw: &[u8], sizes: &[usize]) -> (Memory, Cursor) {
        let binding = FieldBinding {
            source: 8,
            field: 3,
            raw_bytes: raw.len() as u64,
            raw_digest: Sha256::digest(raw).into(),
            build: [3; 32],
            casefold: [4; 32],
        };
        let mut io = Memory::default();
        let mut at = 0;
        let mut folded = FoldCursor::default();
        let mut segment = 0;
        loop {
            let size = sizes[segment as usize % sizes.len()];
            let end = (at + size).min(raw.len());
            let job = PrepareJob {
                unit: segment + 1,
                source: binding.source,
                field: binding.field,
                segment,
                request_digest: [0; 32],
                cursor: folded,
                final_chunk: end == raw.len(),
                bytes: raw[at..end].to_vec(),
            };
            let frame = crate::bulk_frame::encode_job(
                &binding.frames(),
                &job,
                crate::bulk_assembly::MAX_WORK_VALUE,
            )
            .unwrap();
            let frame = crate::bulk_frame::decode_frame(
                &frame,
                &binding.frames(),
                crate::bulk_assembly::MAX_WORK_VALUE,
            )
            .unwrap();
            let job = crate::bulk_frame::decode_job(&frame).unwrap();
            let prepared = prepare_chunk(&folder(), &job, &AtomicBool::new(false)).unwrap();
            folded = prepared.next.clone();
            let frame = crate::bulk_frame::encode_prepared(
                &binding.frames(),
                &prepared,
                crate::bulk_assembly::MAX_WORK_VALUE,
            )
            .unwrap();
            io.work.insert(binding.input_key(segment), frame);
            segment += 1;
            at = end;
            if at == raw.len() {
                break;
            }
        }
        io.input_closed.insert(binding.input_prefix());
        (io, new(binding).unwrap())
    }
    fn reopen(io: &mut Memory, cursor: Cursor) -> Cursor {
        io.cache = None;
        let cursor: Cursor =
            crate::bulk_assembly::decode(&crate::bulk_assembly::encode(&cursor).unwrap()).unwrap();
        validate(io, &cursor, &cursor.binding).unwrap();
        cursor
    }
    fn finish(io: &mut Memory, mut cursor: Cursor) -> Cursor {
        for _ in 0..10_000 {
            if io.output_closed.contains(GRAMS) && !io.input_closed.contains(GRAMS) {
                io.merge_grams();
            }
            let done = step(io, &mut cursor).unwrap();
            cursor = reopen(io, cursor);
            if done {
                return cursor;
            }
        }
        panic!("bounded reduction fixture did not finish");
    }
    fn manifest(io: &mut Memory, cursor: &Cursor) -> FieldManifest {
        crate::bulk_assembly::decode(&io.read_block(cursor.root.as_ref().unwrap()).unwrap())
            .unwrap()
    }

    #[test]
    fn binary_frames_resume_every_unit_unicode_split_expansion_erasure_and_facts() {
        let (mut io, cursor) = setup("aß\0🙂Xabaé".as_bytes(), &[1, 2, 1]);
        let cursor = finish(&mut io, cursor);
        let manifest = manifest(&mut io, &cursor);
        fields::audit_field(&mut io, &manifest, &folder()).unwrap();
        let mut text = String::new();
        let mut after = None;
        while let Some(chunk) = fields::text_page(&mut io, &manifest, after.as_deref()).unwrap() {
            text.push_str(&chunk.body);
            after = Some(chunk.key);
        }
        assert_eq!(text, "ass\0🙂abaé");
        for (query, positions) in [
            ("a", vec![0, 5, 7]),
            ("s\0🙂", vec![2]),
            ("🙂a", vec![4]),
            ("aba", vec![5]),
        ] {
            assert_eq!(
                fields::query_positions_page(&mut io, &manifest, query, None, 64)
                    .unwrap()
                    .positions,
                positions
            );
        }
        let facts = io.output.get(FACTS).unwrap();
        let keys: BTreeSet<_> = facts.iter().map(|(k, _)| k).collect();
        assert_eq!(facts.len(), keys.len());
        assert_eq!(facts.len() as u64, cursor.unique_facts);
        assert!(io.work.is_empty());
        assert!(io.output_closed.contains(FACTS));
    }

    #[test]
    fn empty_and_fully_erased_fields_finish_without_fake_text() {
        for raw in [b"".as_slice(), b"XXX".as_slice()] {
            let (mut io, cursor) = setup(raw, &[1]);
            let cursor = finish(&mut io, cursor);
            let manifest = manifest(&mut io, &cursor);
            assert_eq!(manifest.characters, 0);
            assert_eq!(manifest.utf8_bytes, 0);
            assert!(manifest.text.is_none() && manifest.grams.is_none());
            assert_eq!(cursor.unique_facts, 0);
        }
    }

    #[test]
    fn large_prepared_text_splits_at_utf8_boundary_without_consuming_frame() {
        let raw = format!("a{}", "🙂".repeat(blocks::CHUNK_BYTES / 4));
        let (mut io, mut cursor) = setup(raw.as_bytes(), &[raw.len()]);
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert_eq!(
            cursor.partial.as_ref().unwrap().text_byte,
            blocks::CHUNK_BYTES - 3
        );
        assert_eq!(cursor.next_segment, 0);
        cursor = reopen(&mut io, cursor);
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert_eq!(cursor.partial.as_ref().unwrap().text_byte, raw.len());
        assert_eq!(cursor.partial.as_ref().unwrap().gram_index, 0);
        assert!(io.work.contains_key(&cursor.binding.input_key(0)));
    }

    #[test]
    fn cancellation_and_explicit_eof_are_not_completion() {
        let (mut io, mut cursor) = setup(b"ab", &[2]);
        io.canceled = true;
        let before = crate::bulk_assembly::encode(&cursor).unwrap();
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert_eq!(before, crate::bulk_assembly::encode(&cursor).unwrap());
        io.canceled = false;
        io.input_closed.remove(&cursor.binding.input_prefix());
        for _ in 0..32 {
            if cursor.phase == Phase::PreparedEof {
                break;
            }
            step(&mut io, &mut cursor).unwrap();
        }
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert!(cursor.waiting);
        assert!(!io.output_closed.contains(GRAMS));
        io.input_closed.insert(cursor.binding.input_prefix());
        step(&mut io, &mut cursor).unwrap();
        step(&mut io, &mut cursor).unwrap();
        assert_eq!(cursor.phase, Phase::Grams);
        assert!(!step(&mut io, &mut cursor).unwrap());
        assert!(cursor.waiting);
        io.merge_grams();
        let cursor = finish(&mut io, cursor);
        assert!(cursor.root.is_some());
    }

    #[test]
    fn changed_frame_missing_gram_and_corrupt_resume_are_rejected() {
        let (mut io, mut cursor) = setup(b"aba", &[3]);
        step(&mut io, &mut cursor).unwrap();
        let mut bad = cursor.clone();
        bad.partial.as_mut().unwrap().text_byte = 1;
        assert!(validate(&mut io, &bad, &bad.binding).is_err());
        step(&mut io, &mut cursor).unwrap(); // first unigram
        let mut bad = cursor.clone();
        bad.partial.as_mut().unwrap().gram_width = 2;
        bad.partial.as_mut().unwrap().gram_index += 1;
        assert!(validate(&mut io, &bad, &bad.binding).is_err());
        let mut bad = cursor.clone();
        bad.phase = Phase::FinishGrams;
        assert!(validate(&mut io, &bad, &bad.binding).is_err());
        let key = cursor.binding.input_key(0);
        let raw = io.work.get_mut(&key).unwrap();
        let end = raw.len() - 1;
        raw[end] ^= 1;
        io.cache = None;
        assert!(step(&mut io, &mut cursor).is_err());
        let (mut io, mut cursor) = setup(b"aba", &[3]);
        let key = cursor.binding.input_key(0);
        let frame = io
            .prepared(&key, &cursor.binding.frames())
            .unwrap()
            .unwrap();
        let mut chunk = (*frame.chunk).clone();
        chunk.grams.remove(0);
        let bad = crate::bulk_frame::encode_prepared(
            &cursor.binding.frames(),
            &chunk,
            crate::bulk_assembly::MAX_WORK_VALUE,
        )
        .unwrap();
        io.work.insert(key, bad);
        io.cache = None;
        step(&mut io, &mut cursor).unwrap();
        assert!(step(&mut io, &mut cursor).is_err());
    }

    #[test]
    fn gram_refill_order_and_fact_resume_are_bound() {
        let (mut io, mut cursor) = setup(b"aba", &[3]);
        for _ in 0..32 {
            if cursor.phase == Phase::Grams {
                break;
            }
            step(&mut io, &mut cursor).unwrap();
        }
        io.merge_grams();
        step(&mut io, &mut cursor).unwrap();
        let mut bad = cursor.clone();
        bad.last_gram = Some("wrong".into());
        assert!(validate(&mut io, &bad, &bad.binding).is_err());
        let mut bad = cursor.clone();
        bad.phase = Phase::FinishGrams;
        assert!(validate(&mut io, &bad, &bad.binding).is_err());
        io.work
            .insert(cursor.after_gram.clone().unwrap(), Vec::new());
        assert!(step(&mut io, &mut cursor).is_err());
    }
}
