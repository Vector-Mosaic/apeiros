//! Closed binary lexical-preparation transport, version 1 (all integers LE).
//!
//! Python/Core consumes THIS layout; source qualification and canonical source
//! metadata stay with their existing Core owner, not a new native canonicalizer.
//! `build` is the exact immutable construction-manifest identity; `casefold` is
//! the admitted Folder digest. Scientific strings/revisions are never narrowed
//! to the transport's physical source/field/segment/unit ordinals.
//!
//! Header (128 bytes): magic `RHXBLK01` [0:8], version u16=1 [8:10], kind u16
//! [10:12], flags u32=0 [12:16], build SHA256 [16:48], casefold SHA256 [48:80],
//! unit u64 [80:88], payload length u64 [88:96], checksum [96:128]. Checksum is
//! SHA256(header[0:96] || payload), NOT a payload-only or chained chunk digest.
//! `decode_prefix` permits concatenated frames; `decode_frame` requires EOF.
//!
//! Cursor: raw_bytes u64, folded_scalars u64, tail_count u8 then that many u32
//! Unicode scalars (<=2), pending_count u8 then bytes (<=3), finished u8 (0/1).
//! raw_bytes includes pending bytes; next input begins at exactly raw_bytes.
//!
//! Kind 1 FieldChunk: source u64, field u32, segment u64, cursor, final u8(0/1),
//! raw length u64, raw bytes. A field may span any number of byte-bounded frames.
//! Raw UTF8 can split within a scalar; the cursor carries the incomplete prefix.
//!
//! Kind 2 PreparedChunk: request checksum[32], source u64, field u32, segment u64,
//! successor cursor, folded UTF8 length u64 + bytes, gram count u64, then each
//! gram (width u8 in 1..3, width u32 Unicode scalars, start u64). Rows are emitted
//! by end position then width. Short-gram occurrences are externally deduplicated
//! for membership; all trigram start positions remain exact folded-scalar offsets.
//!
//! Kind 3 FieldBegin: source u64, field u32, variant u8(root=0/delegated=1), name
//! u8(id=0/title=1/content=2/relationships=3), total raw bytes u64, raw SHA256[32].
//! Core owns stream lifecycle, contiguous ordinal/offset admission, raw digest
//! verification, metadata binding and atomic cursor/result persistence. Frame
//! integrity is not independent authentication of the scientific source.
//!
//! Kind 4 BatchState (always last response frame, header unit=0): batch SHA256
//! [32], accepted_this_call u64, accepted_total u64, emitted_total u64, pending
//! u64, failed_total u64, state u8 (idle0/running1/complete2). Cancellation is a
//! separate terminal Driver control, not a fabricated completed response state.
//! Kind 5 UnitError: request checksum[32], code u16 (preparation=1), message byte
//! length u64 + UTF8 (<=256 bytes, native non-content diagnostic).
//!
//! Max payload is a caller-selected TRANSPORT/WORK UNIT budget, not a maximum
//! scientific field size. Oversized input must be split, never dropped/truncated.
use crate::bulk_prepare::{FoldCursor, Gram, PrepareJob, PreparedChunk};
use sha2::{Digest, Sha256};

pub const HEADER_BYTES: usize = 128;
pub const VERSION: u16 = 1;
pub const FIELD_CHUNK: u16 = 1;
pub const PREPARED_CHUNK: u16 = 2;
pub const FIELD_BEGIN: u16 = 3;
pub const BATCH_STATE: u16 = 4;
pub const UNIT_ERROR: u16 = 5;
const MAGIC: &[u8; 8] = b"RHXBLK01";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Binding {
    pub build: [u8; 32],
    pub casefold: [u8; 32],
}

#[derive(Clone, Debug)]
pub struct FrameView<'a> {
    pub kind: u16,
    pub unit: u64,
    pub checksum: [u8; 32],
    pub payload: &'a [u8],
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FieldBegin {
    pub unit: u64,
    pub source: u64,
    pub field: u32,
    pub variant: u8,
    pub name: u8,
    pub raw_bytes: u64,
    pub raw_digest: [u8; 32],
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct BatchState {
    pub batch_digest: [u8; 32],
    pub accepted_this_call: u64,
    pub accepted_total: u64,
    pub emitted_total: u64,
    pub pending: u64,
    pub failed_total: u64,
    pub state: u8,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct UnitError {
    pub unit: u64,
    pub request_digest: [u8; 32],
    pub code: u16,
    pub message: String,
}

fn known_kind(kind: u16) -> bool {
    matches!(
        kind,
        FIELD_CHUNK | PREPARED_CHUNK | FIELD_BEGIN | BATCH_STATE | UNIT_ERROR
    )
}

pub fn decode_prefix<'a>(
    bytes: &'a [u8],
    expected: &Binding,
    max_payload: usize,
) -> Result<(FrameView<'a>, usize), String> {
    let header = bytes
        .get(..HEADER_BYTES)
        .ok_or("truncated bulk frame header")?;
    if &header[..8] != MAGIC {
        return Err("unknown bulk frame magic".into());
    }
    if u16::from_le_bytes(header[8..10].try_into().unwrap()) != VERSION {
        return Err("unsupported bulk frame version".into());
    }
    let kind = u16::from_le_bytes(header[10..12].try_into().unwrap());
    if !known_kind(kind) || header[12..16] != [0; 4] {
        return Err("unknown bulk frame kind or flags".into());
    }
    if header[16..48] != expected.build || header[48..80] != expected.casefold {
        return Err("bulk frame construction or casefold identity mismatch".into());
    }
    let unit = u64::from_le_bytes(header[80..88].try_into().unwrap());
    let length = usize::try_from(u64::from_le_bytes(header[88..96].try_into().unwrap()))
        .map_err(|_| "bulk frame length exceeds address width")?;
    if length > max_payload {
        return Err("bulk frame exceeds transport unit budget".into());
    }
    let end = HEADER_BYTES
        .checked_add(length)
        .ok_or("bulk frame length overflow")?;
    let payload = bytes
        .get(HEADER_BYTES..end)
        .ok_or("truncated bulk frame payload")?;
    let checksum: [u8; 32] = header[96..128].try_into().unwrap();
    let mut digest = Sha256::new();
    digest.update(&header[..96]);
    digest.update(payload);
    let actual: [u8; 32] = digest.finalize().into();
    if checksum != actual {
        return Err("bulk frame checksum mismatch".into());
    }
    Ok((
        FrameView {
            kind,
            unit,
            checksum,
            payload,
        },
        end,
    ))
}

pub fn decode_frame<'a>(
    bytes: &'a [u8],
    expected: &Binding,
    max_payload: usize,
) -> Result<FrameView<'a>, String> {
    let (frame, consumed) = decode_prefix(bytes, expected, max_payload)?;
    if consumed != bytes.len() {
        return Err("trailing bulk frame bytes".into());
    }
    Ok(frame)
}

struct Reader<'a> {
    bytes: &'a [u8],
    offset: usize,
}
impl<'a> Reader<'a> {
    fn new(frame: &'a FrameView<'a>, kind: u16) -> Result<Self, String> {
        if frame.kind != kind {
            return Err("bulk payload has the wrong record kind".into());
        }
        Ok(Self {
            bytes: frame.payload,
            offset: 0,
        })
    }
    fn take(&mut self, count: usize) -> Result<&'a [u8], String> {
        let end = self
            .offset
            .checked_add(count)
            .ok_or("bulk record offset overflow")?;
        let result = self
            .bytes
            .get(self.offset..end)
            .ok_or("truncated bulk record")?;
        self.offset = end;
        Ok(result)
    }
    fn byte(&mut self) -> Result<u8, String> {
        Ok(self.take(1)?[0])
    }
    fn boolean(&mut self) -> Result<bool, String> {
        match self.byte()? {
            0 => Ok(false),
            1 => Ok(true),
            _ => Err("noncanonical bulk boolean".into()),
        }
    }
    fn u32(&mut self) -> Result<u32, String> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    fn u64(&mut self) -> Result<u64, String> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().unwrap()))
    }
    fn scalar(&mut self) -> Result<char, String> {
        char::from_u32(self.u32()?)
            .ok_or_else(|| "bulk record contains a non-Unicode scalar".into())
    }
    fn blob(&mut self) -> Result<&'a [u8], String> {
        let count =
            usize::try_from(self.u64()?).map_err(|_| "bulk byte length exceeds address width")?;
        self.take(count)
    }
    fn cursor(&mut self) -> Result<FoldCursor, String> {
        let raw_bytes = self.u64()?;
        let folded_scalars = self.u64()?;
        let tail_count = self.byte()? as usize;
        if tail_count > 2 {
            return Err("bulk folded suffix exceeds two scalars".into());
        }
        let mut tail = Vec::with_capacity(tail_count);
        for _ in 0..tail_count {
            tail.push(self.scalar()?);
        }
        let pending_count = self.byte()? as usize;
        if pending_count > 3 {
            return Err("bulk UTF-8 suffix exceeds three bytes".into());
        }
        let pending = self.take(pending_count)?.to_vec();
        let finished = self.boolean()?;
        let cursor = FoldCursor {
            raw_bytes,
            folded_scalars,
            tail,
            pending,
            finished,
        };
        cursor.validate()?;
        Ok(cursor)
    }
    fn finish(self) -> Result<(), String> {
        if self.offset != self.bytes.len() {
            Err("trailing bulk record fields".into())
        } else {
            Ok(())
        }
    }
}

pub fn decode_job(frame: &FrameView<'_>) -> Result<PrepareJob, String> {
    let mut input = Reader::new(frame, FIELD_CHUNK)?;
    let source = input.u64()?;
    let field = input.u32()?;
    let segment = input.u64()?;
    let cursor = input.cursor()?;
    if cursor.finished {
        return Err("bulk field already finished".into());
    }
    let final_chunk = input.boolean()?;
    let bytes = input.blob()?.to_vec();
    input.finish()?;
    Ok(PrepareJob {
        unit: frame.unit,
        source,
        field,
        segment,
        request_digest: frame.checksum,
        cursor,
        final_chunk,
        bytes,
    })
}

pub fn decode_prepared(frame: &FrameView<'_>) -> Result<PreparedChunk, String> {
    let mut input = Reader::new(frame, PREPARED_CHUNK)?;
    let request_digest = input.take(32)?.try_into().unwrap();
    let source = input.u64()?;
    let field = input.u32()?;
    let segment = input.u64()?;
    let next = input.cursor()?;
    let folded_utf8 = std::str::from_utf8(input.blob()?)
        .map_err(|_| "prepared text is not UTF-8")?
        .to_owned();
    let count =
        usize::try_from(input.u64()?).map_err(|_| "bulk gram count exceeds address width")?;
    // Smallest gram occupies 13 bytes. Check against remaining wire bytes before
    // allocating from the untrusted count; the frame bound owns total admission.
    if count > (input.bytes.len() - input.offset) / 13 {
        return Err("bulk gram count exceeds payload".into());
    }
    let mut grams = Vec::new();
    grams
        .try_reserve_exact(count)
        .map_err(|_| "cannot reserve bounded decoded grams")?;
    for _ in 0..count {
        let width = input.byte()?;
        if !(1..=3).contains(&width) {
            return Err("bulk gram width is invalid".into());
        }
        let mut scalars = ['\0'; 3];
        for scalar in &mut scalars[..width as usize] {
            *scalar = input.scalar()?;
        }
        let start = input.u64()?;
        if start
            .checked_add(width as u64)
            .is_none_or(|end| end > next.folded_scalars)
        {
            return Err("bulk gram lies outside emitted field prefix".into());
        }
        grams.push(Gram {
            width,
            scalars,
            start,
        });
    }
    input.finish()?;
    Ok(PreparedChunk {
        unit: frame.unit,
        source,
        field,
        segment,
        request_digest,
        next,
        folded_utf8,
        grams,
    })
}

pub fn decode_field_begin(frame: &FrameView<'_>) -> Result<FieldBegin, String> {
    let mut input = Reader::new(frame, FIELD_BEGIN)?;
    let source = input.u64()?;
    let field = input.u32()?;
    let variant = input.byte()?;
    let name = input.byte()?;
    if variant > 1 || name > 3 {
        return Err("unknown bulk projection variant or field name".into());
    }
    let raw_bytes = input.u64()?;
    let raw_digest = input.take(32)?.try_into().unwrap();
    input.finish()?;
    Ok(FieldBegin {
        unit: frame.unit,
        source,
        field,
        variant,
        name,
        raw_bytes,
        raw_digest,
    })
}

pub fn decode_batch_state(frame: &FrameView<'_>) -> Result<BatchState, String> {
    if frame.unit != 0 {
        return Err("bulk state frame has nonzero unit".into());
    }
    let mut input = Reader::new(frame, BATCH_STATE)?;
    let batch_digest = input.take(32)?.try_into().unwrap();
    let accepted_this_call = input.u64()?;
    let accepted_total = input.u64()?;
    let emitted_total = input.u64()?;
    let pending = input.u64()?;
    let failed_total = input.u64()?;
    let state = input.byte()?;
    input.finish()?;
    let state = BatchState {
        batch_digest,
        accepted_this_call,
        accepted_total,
        emitted_total,
        pending,
        failed_total,
        state,
    };
    validate_batch_state(&state)?;
    Ok(state)
}

fn validate_batch_state(state: &BatchState) -> Result<(), String> {
    if state.state > 2
        || state.accepted_this_call > state.accepted_total
        || state.failed_total > state.emitted_total
        || state.emitted_total.checked_add(state.pending) != Some(state.accepted_total)
        || (matches!(state.state, 0 | 2) && state.pending != 0)
    {
        return Err("inconsistent bulk batch state".into());
    }
    Ok(())
}

pub fn decode_unit_error(frame: &FrameView<'_>) -> Result<UnitError, String> {
    let mut input = Reader::new(frame, UNIT_ERROR)?;
    let request_digest = input.take(32)?.try_into().unwrap();
    let code = u16::from_le_bytes(input.take(2)?.try_into().unwrap());
    let raw = input.blob()?;
    if code != 1 || raw.len() > 256 {
        return Err("invalid bulk unit error".into());
    }
    let message = std::str::from_utf8(raw)
        .map_err(|_| "bulk diagnostic is not UTF-8")?
        .to_owned();
    input.finish()?;
    Ok(UnitError {
        unit: frame.unit,
        request_digest,
        code,
        message,
    })
}

/// Builds directly into the one encoded-frame allocation, not payload Vec then
/// a second full copy. The caller includes this buffer in its aggregate budget.
struct Writer {
    bytes: Vec<u8>,
    max_payload: usize,
}
impl Writer {
    fn new(binding: &Binding, kind: u16, unit: u64, max_payload: usize) -> Self {
        let mut bytes = vec![0; HEADER_BYTES];
        bytes[..8].copy_from_slice(MAGIC);
        bytes[8..10].copy_from_slice(&VERSION.to_le_bytes());
        bytes[10..12].copy_from_slice(&kind.to_le_bytes());
        bytes[16..48].copy_from_slice(&binding.build);
        bytes[48..80].copy_from_slice(&binding.casefold);
        bytes[80..88].copy_from_slice(&unit.to_le_bytes());
        Self { bytes, max_payload }
    }
    fn reserve_payload(&mut self, length: usize) -> Result<(), String> {
        if length > self.max_payload {
            return Err("bulk output exceeds transport unit budget; reduce chunk size".into());
        }
        self.bytes
            .try_reserve_exact(length)
            .map_err(|_| "cannot reserve bounded frame output".into())
    }
    fn push(&mut self, bytes: &[u8]) -> Result<(), String> {
        let length = (self.bytes.len() - HEADER_BYTES)
            .checked_add(bytes.len())
            .ok_or("bulk payload size overflow")?;
        if length > self.max_payload {
            return Err("bulk output exceeds transport unit budget; reduce chunk size".into());
        }
        self.bytes
            .try_reserve_exact(bytes.len())
            .map_err(|_| "cannot reserve bounded frame output")?;
        self.bytes.extend_from_slice(bytes);
        Ok(())
    }
    fn byte(&mut self, byte: u8) -> Result<(), String> {
        self.push(&[byte])
    }
    fn u32(&mut self, value: u32) -> Result<(), String> {
        self.push(&value.to_le_bytes())
    }
    fn u64(&mut self, value: u64) -> Result<(), String> {
        self.push(&value.to_le_bytes())
    }
    fn blob(&mut self, bytes: &[u8]) -> Result<(), String> {
        self.u64(bytes.len() as u64)?;
        self.push(bytes)
    }
    fn cursor(&mut self, cursor: &FoldCursor) -> Result<(), String> {
        cursor.validate()?;
        self.u64(cursor.raw_bytes)?;
        self.u64(cursor.folded_scalars)?;
        self.byte(cursor.tail.len() as u8)?;
        for scalar in &cursor.tail {
            self.u32(*scalar as u32)?;
        }
        self.byte(cursor.pending.len() as u8)?;
        self.push(&cursor.pending)?;
        self.byte(u8::from(cursor.finished))
    }
    fn finish(mut self) -> Vec<u8> {
        let length = self.bytes.len() - HEADER_BYTES;
        self.bytes[88..96].copy_from_slice(&(length as u64).to_le_bytes());
        let mut digest = Sha256::new();
        digest.update(&self.bytes[..96]);
        digest.update(&self.bytes[HEADER_BYTES..]);
        self.bytes[96..128].copy_from_slice(&digest.finalize());
        self.bytes
    }
}

fn cursor_bytes(cursor: &FoldCursor) -> usize {
    19 + 4 * cursor.tail.len() + cursor.pending.len()
}

fn sum_bytes(parts: &[usize]) -> Result<usize, String> {
    parts.iter().try_fold(0usize, |total, next| {
        total
            .checked_add(*next)
            .ok_or_else(|| "bulk encoded length overflow".into())
    })
}

pub fn prepared_frame_bytes(chunk: &PreparedChunk) -> Result<usize, String> {
    let grams = chunk.grams.iter().try_fold(0usize, |total, gram| {
        if !(1..=3).contains(&gram.width) {
            return Err("noncanonical prepared gram".to_string());
        }
        total
            .checked_add(9 + 4 * gram.width as usize)
            .ok_or_else(|| "bulk encoded length overflow".to_string())
    })?;
    sum_bytes(&[
        HEADER_BYTES,
        52,
        cursor_bytes(&chunk.next),
        8,
        chunk.folded_utf8.len(),
        8,
        grams,
    ])
}

pub fn encode_job(
    binding: &Binding,
    job: &PrepareJob,
    max_payload: usize,
) -> Result<Vec<u8>, String> {
    if job.cursor.finished {
        return Err("bulk field already finished".into());
    }
    let mut output = Writer::new(binding, FIELD_CHUNK, job.unit, max_payload);
    output.reserve_payload(sum_bytes(&[
        20,
        cursor_bytes(&job.cursor),
        1,
        8,
        job.bytes.len(),
    ])?)?;
    output.u64(job.source)?;
    output.u32(job.field)?;
    output.u64(job.segment)?;
    output.cursor(&job.cursor)?;
    output.byte(u8::from(job.final_chunk))?;
    output.blob(&job.bytes)?;
    Ok(output.finish())
}

pub fn encode_prepared(
    binding: &Binding,
    chunk: &PreparedChunk,
    max_payload: usize,
) -> Result<Vec<u8>, String> {
    let mut output = Writer::new(binding, PREPARED_CHUNK, chunk.unit, max_payload);
    output.reserve_payload(prepared_frame_bytes(chunk)? - HEADER_BYTES)?;
    output.push(&chunk.request_digest)?;
    output.u64(chunk.source)?;
    output.u32(chunk.field)?;
    output.u64(chunk.segment)?;
    output.cursor(&chunk.next)?;
    output.blob(chunk.folded_utf8.as_bytes())?;
    output.u64(chunk.grams.len() as u64)?;
    for gram in &chunk.grams {
        if !(1..=3).contains(&gram.width)
            || gram.scalars[gram.width as usize..]
                .iter()
                .any(|scalar| *scalar != '\0')
        {
            return Err("noncanonical prepared gram".into());
        }
        if gram
            .start
            .checked_add(gram.width as u64)
            .is_none_or(|end| end > chunk.next.folded_scalars)
        {
            return Err("prepared gram lies outside field prefix".into());
        }
        output.byte(gram.width)?;
        for scalar in &gram.scalars[..gram.width as usize] {
            output.u32(*scalar as u32)?;
        }
        output.u64(gram.start)?;
    }
    Ok(output.finish())
}

pub fn encode_field_begin(
    binding: &Binding,
    field: &FieldBegin,
    max_payload: usize,
) -> Result<Vec<u8>, String> {
    if field.variant > 1 || field.name > 3 {
        return Err("unknown bulk projection variant or field name".into());
    }
    let mut output = Writer::new(binding, FIELD_BEGIN, field.unit, max_payload);
    output.reserve_payload(54)?;
    output.u64(field.source)?;
    output.u32(field.field)?;
    output.byte(field.variant)?;
    output.byte(field.name)?;
    output.u64(field.raw_bytes)?;
    output.push(&field.raw_digest)?;
    Ok(output.finish())
}

pub fn encode_batch_state(
    binding: &Binding,
    state: &BatchState,
    max_payload: usize,
) -> Result<Vec<u8>, String> {
    validate_batch_state(state)?;
    let mut output = Writer::new(binding, BATCH_STATE, 0, max_payload);
    output.reserve_payload(73)?;
    output.push(&state.batch_digest)?;
    for value in [
        state.accepted_this_call,
        state.accepted_total,
        state.emitted_total,
        state.pending,
        state.failed_total,
    ] {
        output.u64(value)?;
    }
    output.byte(state.state)?;
    Ok(output.finish())
}

pub fn encode_unit_error(
    binding: &Binding,
    error: &UnitError,
    max_payload: usize,
) -> Result<Vec<u8>, String> {
    if error.code != 1 || error.message.len() > 256 {
        return Err("invalid bulk unit error".into());
    }
    let mut output = Writer::new(binding, UNIT_ERROR, error.unit, max_payload);
    output.reserve_payload(42 + error.message.len())?;
    output.push(&error.request_digest)?;
    output.push(&error.code.to_le_bytes())?;
    output.blob(error.message.as_bytes())?;
    Ok(output.finish())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::bulk_prepare::prepare_chunk;
    use crate::model::Folder;
    use serde_json::json;
    use std::sync::atomic::AtomicBool;

    fn binding() -> Binding {
        Binding {
            build: [1; 32],
            casefold: [2; 32],
        }
    }
    fn job() -> PrepareJob {
        PrepareJob {
            unit: 5,
            source: 6,
            field: 7,
            segment: 8,
            request_digest: [0; 32],
            cursor: FoldCursor::default(),
            final_chunk: true,
            bytes: "xß🦀".as_bytes().to_vec(),
        }
    }
    #[test]
    fn typed_roundtrip_and_request_binding() {
        let binding = binding();
        let bytes = encode_job(&binding, &job(), 4096).unwrap();
        let frame = decode_frame(&bytes, &binding, 4096).unwrap();
        let decoded = decode_job(&frame).unwrap();
        assert_eq!(decoded.bytes, job().bytes);
        assert_eq!(decoded.request_digest, frame.checksum);
        let folder =
            Folder::from_config(json!({"unicode_version":"test","mappings":[[223,"ss"]]})).unwrap();
        let chunk = prepare_chunk(&folder, &decoded, &AtomicBool::new(false)).unwrap();
        let result = encode_prepared(&binding, &chunk, 4096).unwrap();
        assert_eq!(
            decode_prepared(&decode_frame(&result, &binding, 4096).unwrap()).unwrap(),
            chunk
        );
        assert!(decode_job(&decode_frame(&result, &binding, 4096).unwrap()).is_err());
    }
    #[test]
    fn field_descriptor_roundtrip() {
        let field = FieldBegin {
            unit: 1,
            source: 2,
            field: 3,
            variant: 1,
            name: 2,
            raw_bytes: 1_000_000_000,
            raw_digest: [4; 32],
        };
        let bytes = encode_field_begin(&binding(), &field, 4096).unwrap();
        assert_eq!(
            decode_field_begin(&decode_frame(&bytes, &binding(), 4096).unwrap()).unwrap(),
            field
        );
    }
    #[test]
    fn every_truncation_corruption_binding_and_trailing_data_rejected() {
        let binding = binding();
        let bytes = encode_job(&binding, &job(), 4096).unwrap();
        for end in 0..bytes.len() {
            assert!(decode_frame(&bytes[..end], &binding, 4096).is_err());
        }
        for index in [0, 8, 10, 12, 16, 48, 80, 88, 96, 128, bytes.len() - 1] {
            let mut changed = bytes.clone();
            changed[index] ^= 1;
            assert!(decode_frame(&changed, &binding, 4096).is_err());
        }
        let mut changed = binding;
        changed.build[0] ^= 1;
        assert!(decode_frame(&bytes, &changed, 4096).is_err());
        assert!(decode_frame(&bytes, &binding, 1).is_err());
        let joined = [bytes.clone(), bytes.clone()].concat();
        assert!(decode_frame(&joined, &binding, 4096).is_err());
        assert_eq!(
            decode_prefix(&joined, &binding, 4096).unwrap().1,
            bytes.len()
        );
    }
    #[test]
    fn noncanonical_cursor_and_record_counts_rejected_before_allocating() {
        let binding = binding();
        let mut writer = Writer::new(&binding, PREPARED_CHUNK, 1, 4096);
        writer.push(&[0; 32]).unwrap();
        writer.u64(1).unwrap();
        writer.u32(2).unwrap();
        writer.u64(3).unwrap();
        writer.cursor(&FoldCursor::default()).unwrap();
        writer.blob(b"").unwrap();
        writer.u64(u64::MAX).unwrap();
        let bytes = writer.finish();
        assert!(decode_prepared(&decode_frame(&bytes, &binding, 4096).unwrap()).is_err());
        let mut invalid = job();
        invalid.cursor.tail = vec!['a'];
        assert!(encode_job(&binding, &invalid, 4096).is_err());
    }
}
