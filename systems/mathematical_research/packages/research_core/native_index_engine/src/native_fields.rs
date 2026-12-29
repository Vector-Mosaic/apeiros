//! Bounded folded-field construction and readers. Text and occurrence trees are
//! immutable and authenticated by `native_blocks`; neither a writer nor a reader
//! needs to assemble an entire field or a hot trigram's positions in memory.
use crate::native_blocks::{self as blocks, BlockIo, Builder, FieldManifest, Record, TreeRef};
use serde::{Deserialize, Serialize};

type Result<T> = std::result::Result<T, String>;
const MAX_PAGE: usize = 4096;
const MAX_SCAN_SCALARS: usize = blocks::CHUNK_BYTES;
const MAX_CANDIDATES: usize = 256;

fn fail(s: &str) -> String {
    format!("native field: {s}")
}
fn add(a: u64, b: u64) -> Result<u64> {
    a.checked_add(b).ok_or_else(|| fail("offset overflow"))
}
pub(crate) fn text_key(scalar: u64, byte: u64) -> Vec<u8> {
    let mut key = scalar.to_be_bytes().to_vec();
    key.extend_from_slice(&byte.to_be_bytes());
    key
}
fn offsets(key: &[u8]) -> Result<(u64, u64)> {
    if key.len() != 16 {
        return Err(fail("text key width differs"));
    }
    Ok((
        u64::from_be_bytes(key[..8].try_into().unwrap()),
        u64::from_be_bytes(key[8..].try_into().unwrap()),
    ))
}
fn checked_text(row: Record) -> Result<TextChunk> {
    let (scalar_offset, offset) = offsets(&row.key)?;
    if row.value.is_empty() || row.value.len() > blocks::CHUNK_BYTES {
        return Err(fail("text chunk envelope differs"));
    }
    let body = String::from_utf8(row.value).map_err(|_| fail("text chunk is not UTF-8"))?;
    let characters = body.chars().count() as u64;
    add(scalar_offset, characters)?;
    add(offset, body.len() as u64)?;
    Ok(TextChunk {
        key: row.key,
        offset,
        scalar_offset,
        characters,
        body,
    })
}
fn checked_manifest(m: &FieldManifest) -> Result<()> {
    m.check()?;
    if (m.characters == 0) != (m.utf8_bytes == 0) || (m.characters == 0) != m.grams.is_none() {
        return Err(fail("field totals/tree presence differs"));
    }
    if let Some(root) = &m.text {
        let (last_scalar, last_byte) = offsets(&root.last)?;
        if root.first != text_key(0, 0)
            || root.count > m.characters
            || last_scalar >= m.characters
            || last_byte >= m.utf8_bytes
            || last_byte < last_scalar
        {
            return Err(fail("text directory bounds differ"));
        }
    }
    Ok(())
}

/// Check both adjacent directory boundaries before returning text from a chunk.
/// Hash-valid but overlapping/gapped rows must not make a random read disagree
/// with the immediately neighboring streamed text. Full-directory qualification
/// is still the independent verifier's job, not a scan hidden in every read.
fn checked_coverage<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    chunk: &TextChunk,
) -> Result<()> {
    let end_scalar = add(chunk.scalar_offset, chunk.characters)?;
    let end_byte = add(chunk.offset, chunk.body.len() as u64)?;
    if end_scalar > m.characters || end_byte > m.utf8_bytes {
        return Err(fail("text chunk exceeds manifest totals"));
    }
    let next = blocks::seek(io, m.text.as_ref(), Some(&chunk.key), true)?;
    match next {
        Some(next)
            if next.key == text_key(end_scalar, end_byte)
                && end_scalar < m.characters
                && end_byte < m.utf8_bytes =>
        {
            ()
        }
        None if end_scalar == m.characters && end_byte == m.utf8_bytes => (),
        _ => return Err(fail("text directory overlaps or has a gap after chunk")),
    }
    if chunk.key == text_key(0, 0) {
        return Ok(());
    }
    // A fixed-width big-endian predecessor fence gives a strict floor without
    // inventing or incrementing a source/scientific identifier.
    let mut fence = chunk.key.clone();
    let index = fence
        .iter()
        .rposition(|b| *b != 0)
        .ok_or_else(|| fail("noninitial text chunk has no predecessor fence"))?;
    fence[index] -= 1;
    fence[index + 1..].fill(255);
    let prior = checked_text(
        blocks::floor(io, m.text.as_ref(), &fence)?
            .ok_or_else(|| fail("text chunk predecessor absent"))?,
    )?;
    if add(prior.scalar_offset, prior.characters)? != chunk.scalar_offset
        || add(prior.offset, prior.body.len() as u64)? != chunk.offset
    {
        return Err(fail("text directory overlaps or has a gap before chunk"));
    }
    Ok(())
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct TextBuilder {
    tree: Builder,
    // Received positions, including the canonical chunk not yet emitted.
    utf8_bytes: u64,
    characters: u64,
    written_bytes: u64,
    written_characters: u64,
    pending: String,
    finished: bool,
}
impl Default for TextBuilder {
    fn default() -> Self {
        Self {
            tree: Builder::default(),
            utf8_bytes: 0,
            characters: 0,
            written_bytes: 0,
            written_characters: 0,
            pending: String::new(),
            finished: false,
        }
    }
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct TextSummary {
    pub utf8_bytes: u64,
    pub characters: u64,
    pub root: Option<TreeRef>,
}
impl TextBuilder {
    fn flush_pending<I: BlockIo + ?Sized>(&mut self, io: &mut I) -> Result<()> {
        if self.pending.is_empty() {
            return Ok(());
        }
        let next_bytes = add(self.written_bytes, self.pending.len() as u64)?;
        let next_characters = add(self.written_characters, self.pending.chars().count() as u64)?;
        self.tree.push(
            io,
            text_key(self.written_characters, self.written_bytes),
            self.pending.as_bytes().to_vec(),
        )?;
        self.pending.clear();
        self.written_bytes = next_bytes;
        self.written_characters = next_characters;
        Ok(())
    }
    pub(crate) fn append<I: BlockIo + ?Sized>(
        &mut self,
        io: &mut I,
        scalar_start: u64,
        byte_start: u64,
        text: &str,
    ) -> Result<()> {
        if self.finished {
            return Err(fail("text builder is closed"));
        }
        if scalar_start != self.characters || byte_start != self.utf8_bytes {
            return Err(fail("text append is not contiguous"));
        }
        // Empty prepared chunks can occur when a source chunk ends mid-scalar.
        if text.is_empty() {
            return Ok(());
        }
        if text.len() > blocks::CHUNK_BYTES {
            return Err(fail("text chunk exceeds envelope"));
        }
        let next_bytes = add(self.utf8_bytes, text.len() as u64)?;
        let next_characters = add(self.characters, text.chars().count() as u64)?;
        let mut remaining = text;
        while !remaining.is_empty() {
            let capacity = blocks::CHUNK_BYTES - self.pending.len();
            let mut take = capacity.min(remaining.len());
            while !remaining.is_char_boundary(take) {
                take -= 1;
            }
            self.pending.push_str(&remaining[..take]);
            remaining = &remaining[take..];
            // Flush at the maximal UTF-8 boundary: either the chunk is exactly
            // full, or the next known scalar cannot fit. Holding a short tail
            // until the next append/finish removes input partition dependence.
            if self.pending.len() == blocks::CHUNK_BYTES || !remaining.is_empty() {
                self.flush_pending(io)?;
            }
        }
        self.utf8_bytes = next_bytes;
        self.characters = next_characters;
        Ok(())
    }
    pub(crate) fn validate<I: BlockIo + ?Sized>(&self, io: &mut I) -> Result<()> {
        if self.finished
            || self.pending.len() >= blocks::CHUNK_BYTES
            || add(self.written_bytes, self.pending.len() as u64)? != self.utf8_bytes
            || add(self.written_characters, self.pending.chars().count() as u64)? != self.characters
        {
            return Err(fail("text checkpoint pending offsets differ"));
        }
        self.tree.validate(io)?;
        match self.tree.last_record(io)? {
            None if self.written_characters == 0 && self.written_bytes == 0 => Ok(()),
            Some(row) => {
                let chunk = checked_text(row)?;
                if add(chunk.scalar_offset, chunk.characters)? != self.written_characters
                    || add(chunk.offset, chunk.body.len() as u64)? != self.written_bytes
                {
                    return Err(fail("text checkpoint offsets differ"));
                }
                if chunk.body.len() < blocks::CHUNK_BYTES
                    && self
                        .pending
                        .chars()
                        .next()
                        .is_none_or(|ch| chunk.body.len() + ch.len_utf8() <= blocks::CHUNK_BYTES)
                {
                    return Err(fail("text checkpoint chunk is not a maximal UTF-8 prefix"));
                }
                Ok(())
            }
            _ => Err(fail("empty text checkpoint has nonzero offsets")),
        }
    }
    pub(crate) fn finish<I: BlockIo + ?Sized>(&mut self, io: &mut I) -> Result<TextSummary> {
        if self.finished {
            return Err(fail("text builder is closed"));
        }
        self.flush_pending(io)?;
        let result = TextSummary {
            utf8_bytes: self.utf8_bytes,
            characters: self.characters,
            root: self.tree.finish(io)?,
        };
        self.finished = true;
        Ok(result)
    }
    pub(crate) fn offsets(&self) -> (u64, u64) {
        (self.characters, self.utf8_bytes)
    }
}

/// Feed externally sorted unique gram records. Short grams occur exactly once
/// with position zero; trigram records retain every scalar start position.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct GramBuilder {
    tree: Builder,
}
impl GramBuilder {
    pub(crate) fn checkpoint_boundary(&self) -> (u64, Option<Vec<u8>>) {
        (self.tree.record_count(), self.tree.last_key())
    }
    pub(crate) fn push<I: BlockIo + ?Sized>(
        &mut self,
        io: &mut I,
        gram: &str,
        position: u64,
    ) -> Result<()> {
        if gram.chars().count() < 3 && position != 0 {
            return Err(fail("short gram has a position"));
        }
        self.tree
            .push(io, blocks::gram_key(gram, position)?, Vec::new())
    }
    pub(crate) fn validate<I: BlockIo + ?Sized>(&self, io: &mut I) -> Result<()> {
        self.tree.validate(io)?;
        if let Some(row) = self.tree.last_record(io)? {
            decode_occurrence(row, None)?;
        }
        Ok(())
    }
    pub(crate) fn finish<I: BlockIo + ?Sized>(&mut self, io: &mut I) -> Result<Option<TreeRef>> {
        self.tree.finish(io)
    }
}
pub(crate) fn assemble(text: TextSummary, grams: Option<TreeRef>) -> Result<FieldManifest> {
    let m = FieldManifest {
        r#type: "field-v2".into(),
        utf8_bytes: text.utf8_bytes,
        characters: text.characters,
        text: text.root,
        grams,
    };
    checked_manifest(&m)?;
    Ok(m)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct TextChunk {
    pub key: Vec<u8>,
    pub offset: u64,
    pub scalar_offset: u64,
    pub characters: u64,
    pub body: String,
}
pub(crate) fn text_page<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    after_key: Option<&[u8]>,
) -> Result<Option<TextChunk>> {
    checked_manifest(m)?;
    if let Some(key) = after_key {
        offsets(key)?;
    }
    let chunk = blocks::seek(io, m.text.as_ref(), after_key, after_key.is_some())?
        .map(checked_text)
        .transpose()?;
    if let Some(chunk) = &chunk {
        checked_coverage(io, m, chunk)?;
    }
    Ok(chunk)
}
fn manifest_binding(m: &FieldManifest) -> Result<String> {
    Ok(crate::model::digest(
        &serde_json::to_vec(m).map_err(|e| e.to_string())?,
    ))
}
/// One authenticated text chunk per step; the caller durably saves this small
/// cursor between steps. Gram equality is independently streamed by the verifier.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct TextAudit {
    binding: String,
    after: Option<Vec<u8>>,
    bytes: u64,
    scalars: u64,
    done: bool,
    // Never deserialize a claim of validated completion. The first step after
    // reopen must authenticate the boundary before done() can become true.
    #[serde(skip)]
    validated: bool,
}
impl TextAudit {
    pub(crate) fn new(m: &FieldManifest) -> Result<Self> {
        checked_manifest(m)?;
        Ok(Self {
            binding: manifest_binding(m)?,
            after: None,
            bytes: 0,
            scalars: 0,
            done: false,
            validated: true,
        })
    }
    pub(crate) fn done(&self) -> bool {
        self.done && self.validated
    }
    pub(crate) fn step<I: BlockIo + ?Sized>(
        &mut self,
        io: &mut I,
        m: &FieldManifest,
    ) -> Result<Option<TextChunk>> {
        self.validated = false;
        checked_manifest(m)?;
        if self.binding != manifest_binding(m)?
            || self.bytes > m.utf8_bytes
            || self.scalars > m.characters
        {
            return Err(fail("text audit cursor binding differs"));
        }
        // This cursor records progress, not a proof of the skipped prefix. Its
        // durable custody belongs to the caller. Still authenticate its exact
        // boundary and reject malformed or prematurely completed checkpoints.
        match &self.after {
            Some(key) => {
                let value = blocks::get(io, m.text.as_ref(), key)?
                    .ok_or_else(|| fail("text audit boundary absent"))?;
                let prior = checked_text(Record {
                    key: key.clone(),
                    value,
                })?;
                checked_coverage(io, m, &prior)?;
                if add(prior.offset, prior.body.len() as u64)? != self.bytes
                    || add(prior.scalar_offset, prior.characters)? != self.scalars
                {
                    return Err(fail("text audit boundary totals differ"));
                }
            }
            None if self.bytes == 0 && self.scalars == 0 => (),
            None => return Err(fail("text audit boundary missing")),
        }
        if self.done {
            if self.bytes != m.utf8_bytes
                || self.scalars != m.characters
                || self.after.as_ref() != m.text.as_ref().map(|r| &r.last)
            {
                return Err(fail("text audit completion differs"));
            }
            self.validated = true;
            return Ok(None);
        }
        let chunk = text_page(io, m, self.after.as_deref())?;
        match &chunk {
            Some(chunk) => {
                if chunk.offset != self.bytes || chunk.scalar_offset != self.scalars {
                    return Err(fail("text chunks are not contiguous"));
                }
                self.bytes = add(self.bytes, chunk.body.len() as u64)?;
                self.scalars = add(self.scalars, chunk.characters)?;
                self.after = Some(chunk.key.clone());
            }
            None => {
                if self.bytes != m.utf8_bytes || self.scalars != m.characters {
                    return Err(fail("text manifest totals differ"));
                }
                self.done = true;
            }
        }
        self.validated = true;
        Ok(chunk)
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Occurrence {
    pub gram: String,
    pub position: u64,
}
fn decode_occurrence(row: Record, characters: Option<u64>) -> Result<Occurrence> {
    if !row.value.is_empty() {
        return Err(fail("gram record has a payload"));
    }
    let (gram, position) = blocks::decode_gram(&row.key)?;
    let width = gram.chars().count() as u64;
    if (width < 3 && position != 0)
        || characters.is_some_and(|n| {
            if width < 3 {
                n < width
            } else {
                position > n.saturating_sub(3) || n < 3
            }
        })
    {
        return Err(fail("gram occurrence exceeds field bounds"));
    }
    Ok(Occurrence { gram, position })
}
#[derive(Clone, Debug)]
pub(crate) struct GramPage {
    pub items: Vec<Occurrence>,
    pub next_after: Option<Vec<u8>>,
    pub has_more: bool,
}
pub(crate) fn gram_page<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    after: Option<&[u8]>,
    limit: usize,
) -> Result<GramPage> {
    checked_manifest(m)?;
    if limit == 0 || limit > MAX_PAGE {
        return Err(fail("gram page limit differs"));
    }
    if let Some(key) = after {
        blocks::decode_gram(key)?;
    }
    let rows = blocks::range(
        io,
        m.grams.as_ref(),
        after,
        after.is_some(),
        limit + 1,
        blocks::CHUNK_BYTES,
    )?;
    let prefetched_more = rows.len() > limit;
    let mut next = after.map(<[u8]>::to_vec);
    let mut items = Vec::with_capacity(rows.len().min(limit));
    for row in rows.into_iter().take(limit) {
        next = Some(row.key.clone());
        items.push(decode_occurrence(row, Some(m.characters))?);
    }
    // A malformed oversized later row can exhaust the byte budget before the
    // count limit. Do not misreport that as end-of-tree: its next page must read
    // and reject it instead of silently dropping it from an audit.
    let has_more = prefetched_more
        || match (next.as_deref(), m.grams.as_ref()) {
            (Some(key), Some(root)) => key < root.last.as_slice(),
            (None, Some(_)) => true,
            _ => false,
        };
    Ok(GramPage {
        items,
        next_after: next,
        has_more,
    })
}

fn containing<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    scalar: u64,
) -> Result<TextChunk> {
    checked_manifest(m)?;
    let row = blocks::floor(io, m.text.as_ref(), &text_key(scalar, u64::MAX))?
        .ok_or_else(|| fail("text position has no chunk"))?;
    let chunk = checked_text(row)?;
    if scalar < chunk.scalar_offset || scalar >= add(chunk.scalar_offset, chunk.characters)? {
        return Err(fail("text chunk does not cover requested position"));
    }
    checked_coverage(io, m, &chunk)?;
    Ok(chunk)
}
/// Return the covering chunk only after authenticating its neighboring coverage
/// and the caller's exact UTF-8 byte/scalar cursor. EOF is handled by the caller.
pub(crate) fn verified_text_at<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    scalar: u64,
    byte: u64,
) -> Result<TextChunk> {
    let chunk = containing(io, m, scalar)?;
    let at = usize::try_from(
        byte.checked_sub(chunk.offset)
            .ok_or_else(|| fail("text byte cursor precedes chunk"))?,
    )
    .map_err(|_| fail("text byte cursor overflow"))?;
    if at >= chunk.body.len()
        || !chunk.body.is_char_boundary(at)
        || add(chunk.scalar_offset, chunk.body[..at].chars().count() as u64)? != scalar
    {
        return Err(fail("text byte/scalar cursor differs"));
    }
    Ok(chunk)
}
fn following<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    prior: &TextChunk,
) -> Result<Option<TextChunk>> {
    let next = text_page(io, m, Some(&prior.key))?;
    let end_bytes = add(prior.offset, prior.body.len() as u64)?;
    let end_scalars = add(prior.scalar_offset, prior.characters)?;
    match &next {
        Some(next) if next.offset == end_bytes && next.scalar_offset == end_scalars => (),
        None if end_bytes == m.utf8_bytes && end_scalars == m.characters => (),
        _ => return Err(fail("text chunks are not contiguous")),
    }
    Ok(next)
}
/// Compare only the requested substring, retaining at most one text chunk.
fn literal_at<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    position: u64,
    query: &str,
) -> Result<bool> {
    let mut chunk = containing(io, m, position)?;
    let mut skip = usize::try_from(position - chunk.scalar_offset)
        .map_err(|_| fail("scalar offset overflow"))?;
    let mut query_chars = query.chars().peekable();
    loop {
        for actual in chunk.body.chars().skip(skip) {
            let Some(expected) = query_chars.next() else {
                return Ok(true);
            };
            if expected != actual {
                return Ok(false);
            }
            if query_chars.peek().is_none() {
                return Ok(true);
            }
        }
        let Some(next) = following(io, m, &chunk)? else {
            return Ok(query_chars.peek().is_none());
        };
        chunk = next;
        skip = 0;
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct PositionPage {
    pub positions: Vec<u64>,
    /// Exclusive resume start: last *examined* candidate/start, not last hit.
    pub next_after: Option<u64>,
    pub has_more: bool,
}
fn finished(positions: Vec<u64>, next_after: Option<u64>) -> PositionPage {
    PositionPage {
        positions,
        next_after,
        has_more: false,
    }
}
fn short_page<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    query: &str,
    after: Option<u64>,
    limit: usize,
    width: u64,
) -> Result<PositionPage> {
    // Short-presence lookup avoids scanning fields known not to contain a term.
    match blocks::get(io, m.grams.as_ref(), &blocks::gram_key(query, 0)?)? {
        None => return Ok(finished(Vec::new(), after)),
        Some(value) if value.is_empty() => (),
        Some(_) => return Err(fail("short gram record has a payload")),
    }
    let start = match after {
        Some(p) => match p.checked_add(1) {
            Some(p) => p,
            None => return Ok(finished(Vec::new(), after)),
        },
        None => 0,
    };
    let last = m.characters - width;
    if start > last {
        return Ok(finished(Vec::new(), after));
    }
    let mut chunk = containing(io, m, start)?;
    let mut scalar = start;
    let mut skip =
        usize::try_from(start - chunk.scalar_offset).map_err(|_| fail("scalar offset overflow"))?;
    let mut previous: Option<char> = None;
    let mut q = query.chars();
    let first = q.next().unwrap();
    let second = q.next();
    let mut positions = Vec::new();
    let mut scanned = 0usize;
    let mut examined = after;
    loop {
        for ch in chunk.body.chars().skip(skip) {
            let candidate = if width == 1 {
                Some((scalar, ch == first))
            } else {
                previous.map(|prior| (scalar - 1, prior == first && Some(ch) == second))
            };
            previous = Some(ch);
            scalar = add(scalar, 1)?;
            if let Some((position, matches)) = candidate {
                if position > last {
                    return Ok(finished(positions, examined));
                }
                examined = Some(position);
                scanned += 1;
                if matches {
                    positions.push(position);
                }
                if position == last {
                    return Ok(finished(positions, examined));
                }
                if scanned == MAX_SCAN_SCALARS || positions.len() == limit {
                    return Ok(PositionPage {
                        positions,
                        next_after: examined,
                        has_more: true,
                    });
                }
            }
        }
        let Some(next) = following(io, m, &chunk)? else {
            return Ok(finished(positions, examined));
        };
        chunk = next;
        skip = 0;
    }
}
pub(crate) fn query_positions_page<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    query: &str,
    after_position: Option<u64>,
    limit: usize,
) -> Result<PositionPage> {
    checked_manifest(m)?;
    if limit == 0 || limit > MAX_PAGE {
        return Err(fail("position page limit differs"));
    }
    let width = query.chars().count() as u64;
    if width == 0 {
        return Err(fail("empty lexical query"));
    }
    if width > m.characters {
        return Ok(finished(Vec::new(), after_position));
    }
    if width < 3 {
        return short_page(io, m, query, after_position, limit, width);
    }
    let first: String = query.chars().take(3).collect();
    let mut examined = after_position;
    let mut positions = Vec::new();
    let lower = blocks::gram_key(&first, examined.unwrap_or(0))?;
    let candidates = blocks::range_through_prefix(
        io,
        m.grams.as_ref(),
        Some(&lower),
        examined.is_some(),
        MAX_CANDIDATES,
        blocks::CHUNK_BYTES,
        Some(&lower[..lower.len() - 8]),
    )?;
    let mut gram = String::with_capacity(12);
    let mut key = Vec::with_capacity(22);
    // Candidate/output count and field memory are bounded. Per-candidate work
    // remains proportional to the caller's query length, including authenticated
    // positional intersection and exact literal verification. This is not a
    // qualified signal/replay bound for an arbitrarily long query operation.
    for row in candidates {
        let candidate = decode_occurrence(row, Some(m.characters))?;
        if candidate.gram != first {
            return Ok(finished(positions, examined));
        }
        let position = candidate.position;
        examined = Some(position);
        if position > m.characters - width {
            return Ok(finished(positions, examined));
        }
        let mut chars = query.chars();
        let mut a = chars.next().unwrap();
        let mut b = chars.next().unwrap();
        let mut offset = 0u64;
        let mut matches = true;
        for c in chars {
            if offset != 0 {
                gram.clear();
                gram.extend([a, b, c]);
                blocks::write_gram_key(&mut key, &gram, add(position, offset)?)?;
                match blocks::get(io, m.grams.as_ref(), &key)? {
                    Some(value) if value.is_empty() => (),
                    Some(_) => return Err(fail("gram record has a payload")),
                    None => {
                        matches = false;
                        break;
                    }
                }
            }
            a = b;
            b = c;
            offset += 1;
        }
        if matches {
            if !literal_at(io, m, position, query)? {
                return Err(fail(
                    "native positional result differs from exact substring",
                ));
            }
            positions.push(position);
        }
        if positions.len() == limit {
            break;
        }
    }
    let lower = blocks::gram_key(&first, examined.unwrap_or(0))?;
    let has_more = match blocks::seek(io, m.grams.as_ref(), Some(&lower), examined.is_some())? {
        Some(row) => {
            let row = decode_occurrence(row, Some(m.characters))?;
            row.gram == first && row.position <= m.characters - width
        }
        None => false,
    };
    Ok(PositionPage {
        positions,
        next_after: examined,
        has_more,
    })
}

/// Complete bounded-memory audit for existing small fixture/structural routes.
/// This intentionally checks both directions and can be expensive (point checks
/// per scalar/gram and short-term scans). It is NOT the production resumable
/// whole-field verifier; that owner consumes text/gram pages independently.
pub(crate) fn audit_field<I: BlockIo + ?Sized>(
    io: &mut I,
    m: &FieldManifest,
    folder: &crate::model::Folder,
) -> Result<()> {
    let mut audit = TextAudit::new(m)?;
    let mut tail = std::collections::VecDeque::<char>::new();
    let mut position = 0u64;
    while !audit.done() {
        if let Some(chunk) = audit.step(io, m)? {
            for ch in chunk.body.chars() {
                if folder
                    .mappings
                    .get(&ch)
                    .is_some_and(|folded| folded != &ch.to_string())
                {
                    return Err(fail("field text is not casefolded"));
                }
                tail.push_back(ch);
                if tail.len() > 3 {
                    tail.pop_front();
                }
                for width in 1..=tail.len() {
                    let gram: String = tail.iter().skip(tail.len() - width).collect();
                    let start = if width == 3 { position - 2 } else { 0 };
                    match blocks::get(io, m.grams.as_ref(), &blocks::gram_key(&gram, start)?)? {
                        Some(value) if value.is_empty() => (),
                        _ => return Err(fail("field text has no matching gram fact")),
                    }
                }
                position = add(position, 1)?;
            }
        }
    }
    let mut after = None;
    loop {
        let page = gram_page(io, m, after.as_deref(), 256)?;
        for item in page.items {
            if item.gram.chars().count() == 3 {
                if !literal_at(io, m, item.position, &item.gram)? {
                    return Err(fail("trigram fact differs from exact text"));
                }
            } else {
                let mut position_after = None;
                loop {
                    let found = query_positions_page(io, m, &item.gram, position_after, 1)?;
                    if !found.positions.is_empty() {
                        break;
                    }
                    if !found.has_more {
                        return Err(fail("short gram has no literal occurrence"));
                    }
                    if found.next_after == position_after {
                        return Err(fail("short gram audit cursor did not advance"));
                    }
                    position_after = found.next_after;
                }
            }
        }
        if !page.has_more {
            break;
        }
        if page.next_after == after {
            return Err(fail("gram audit cursor did not advance"));
        }
        after = page.next_after;
    }
    Ok(())
}

/// Embedded selected staging guard, never executed by source inspection.
pub(crate) fn guard() -> Result<serde_json::Value> {
    use std::collections::{BTreeMap, BTreeSet};
    #[derive(Default)]
    struct MemoryIo(BTreeMap<String, Vec<u8>>);
    impl BlockIo for MemoryIo {
        fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
            self.0
                .get(digest)
                .cloned()
                .ok_or_else(|| fail("guard block missing"))
        }
        fn write_block(&mut self, body: &[u8]) -> Result<String> {
            let digest = crate::model::digest(body);
            self.0.insert(digest.clone(), body.to_vec());
            Ok(digest)
        }
    }
    fn require(value: bool, message: &str) -> Result<()> {
        if value {
            Ok(())
        } else {
            Err(fail(message))
        }
    }
    fn build(io: &mut MemoryIo, chunks: &[&str]) -> Result<FieldManifest> {
        let mut text = TextBuilder::default();
        let mut all = String::new();
        for chunk in chunks {
            let (scalar, byte) = text.offsets();
            text.append(io, scalar, byte, chunk)?;
            // A restart after every chunk preserves the actual builder frontier.
            text = serde_json::from_slice(&serde_json::to_vec(&text).map_err(|e| e.to_string())?)
                .map_err(|e| e.to_string())?;
            text.validate(io)?;
            all.push_str(chunk);
        }
        let chars: Vec<char> = all.chars().collect();
        let mut rows = BTreeSet::new();
        for width in 1..=3 {
            for (position, window) in chars.windows(width).enumerate() {
                let gram: String = window.iter().collect();
                rows.insert((gram, if width < 3 { 0 } else { position as u64 }));
            }
        }
        // Escaped gram encoding, not tuple ordering, owns the physical key order.
        let mut sorted: Vec<_> = rows
            .into_iter()
            .map(|(g, p)| Ok((blocks::gram_key(&g, p)?, g, p)))
            .collect::<Result<_>>()?;
        sorted.sort_by(|a, b| a.0.cmp(&b.0));
        let mut grams = GramBuilder::default();
        for (_, gram, position) in sorted {
            grams.push(io, &gram, position)?;
        }
        grams.validate(io)?;
        assemble(text.finish(io)?, grams.finish(io)?)
    }
    let mut io = MemoryIo::default();
    let mut manifest = build(&mut io, &["aé", "\0", "🙂a", "é\0🙂", "aba", "ba"])?;
    let whole = "aé\0🙂aé\0🙂ababa";
    let unpartitioned = build(&mut io, &[whole])?;
    require(
        serde_json::to_vec(&manifest).map_err(|e| e.to_string())?
            == serde_json::to_vec(&unpartitioned).map_err(|e| e.to_string())?,
        "field manifest depends on append partition",
    )?;
    // Exercise reader crossing separately with deliberately fine, contiguous
    // physical chunks. Canonical writer root equality is checked above/below.
    let mut fine = Builder::default();
    let mut scalar = 0;
    let mut byte = 0;
    for text in ["aé", "\0", "🙂a", "é\0🙂", "aba", "ba"] {
        fine.push(&mut io, text_key(scalar, byte), text.as_bytes().to_vec())?;
        scalar += text.chars().count() as u64;
        byte += text.len() as u64;
    }
    manifest.text = fine.finish(&mut io)?;
    let chars: Vec<char> = whole.chars().collect();
    for query in [
        "a",
        "é",
        "\0",
        "🙂",
        "é\0",
        "\0🙂",
        "🙂a",
        "aé\0",
        "é\0🙂a",
        "aba",
        "ba",
        "missing",
    ] {
        let q: Vec<char> = query.chars().collect();
        let expected: Vec<u64> = if q.is_empty() {
            Vec::new()
        } else {
            chars
                .windows(q.len())
                .enumerate()
                .filter_map(|(i, w)| (w == q.as_slice()).then_some(i as u64))
                .collect()
        };
        let mut found = Vec::new();
        let mut after = None;
        loop {
            let page = query_positions_page(&mut io, &manifest, query, after, 1)?;
            found.extend(page.positions);
            if !page.has_more {
                break;
            }
            require(page.next_after != after, "query cursor did not advance")?;
            after = page.next_after;
        }
        require(found == expected, "cross-chunk literal positions differ")?;
    }
    let mut audit = TextAudit::new(&manifest)?;
    let mut reconstructed = String::new();
    while !audit.done() {
        if let Some(chunk) = audit.step(&mut io, &manifest)? {
            reconstructed.push_str(&chunk.body);
        }
    }
    require(reconstructed == whole, "streaming text audit differs")?;
    let mut resumed_audit: TextAudit =
        serde_json::from_slice(&serde_json::to_vec(&audit).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
    require(
        !resumed_audit.done(),
        "deserialized completion was trusted before readback",
    )?;
    require(
        resumed_audit.step(&mut io, &manifest)?.is_none() && resumed_audit.done(),
        "completed text audit did not reopen",
    )?;
    let folder = crate::model::Folder::from_config(serde_json::json!({
        "unicode_version":"field-guard-identity", "mappings":[]}))?;
    audit_field(&mut io, &manifest, &folder)?;
    let facts = gram_page(&mut io, &manifest, None, MAX_PAGE)?.items;
    for omit_a in [true, false] {
        let mut rows = std::collections::BTreeMap::new();
        for fact in &facts {
            if omit_a && fact.gram == "a" {
                continue;
            }
            rows.insert(
                blocks::gram_key(&fact.gram, fact.position)?,
                (fact.gram.clone(), fact.position),
            );
        }
        if !omit_a {
            rows.insert(blocks::gram_key("aé\0", 1)?, ("aé\0".into(), 1));
        }
        let mut grams = GramBuilder::default();
        for (_, (gram, position)) in rows {
            grams.push(&mut io, &gram, position)?;
        }
        let mut altered = manifest.clone();
        altered.grams = grams.finish(&mut io)?;
        require(
            audit_field(&mut io, &altered, &folder).is_err(),
            "missing or extraneous gram fact passed bidirectional audit",
        )?;
    }
    let capitalized = build(&mut io, &["A"])?;
    let folding = crate::model::Folder::from_config(serde_json::json!({
        "unicode_version":"field-guard-mapping", "mappings":[[65,"a"]]}))?;
    require(
        audit_field(&mut io, &capitalized, &folding).is_err(),
        "non-casefolded field passed audit",
    )?;
    // Rehashing malformed directories must not turn local overlap/gap into a
    // legitimate random-read result, even when the requested literal fits wholly
    // inside one selected chunk and would otherwise return before traversal.
    let base = build(&mut io, &["abcdef"])?;
    for rows in [
        vec![(0, 0, "abcdef"), (3, 3, "def")],
        vec![(0, 0, "ab"), (3, 3, "def")],
        vec![(1, 1, "bcdef")],
    ] {
        let mut tree = Builder::default();
        for (scalar, byte, text) in rows {
            tree.push(&mut io, text_key(scalar, byte), text.as_bytes().to_vec())?;
        }
        let mut altered = base.clone();
        altered.text = tree.finish(&mut io)?;
        require(
            text_page(&mut io, &altered, None).is_err(),
            "noncontiguous text directory accepted by chunk reader",
        )?;
        require(
            query_positions_page(&mut io, &altered, "def", None, 1).is_err(),
            "noncontiguous text directory accepted by random literal read",
        )?;
    }
    let mut invalid_audit = TextAudit::new(&manifest)?;
    invalid_audit.done = true;
    require(
        invalid_audit.step(&mut io, &manifest).is_err(),
        "premature completed audit accepted",
    )?;
    require(
        query_positions_page(&mut io, &manifest, "", None, 1).is_err(),
        "empty query accepted",
    )?;
    require(
        query_positions_page(&mut io, &manifest, "a", None, 0).is_err(),
        "zero page accepted",
    )?;
    // Exercise a real saved leaf frontier, not only serializing a pending leaf.
    let mut large = TextBuilder::default();
    let chunk = "x".repeat(blocks::CHUNK_BYTES);
    for _ in 0..3 {
        let (scalar, byte) = large.offsets();
        large.append(&mut io, scalar, byte, &chunk)?;
        large = serde_json::from_slice(&serde_json::to_vec(&large).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
        large.validate(&mut io)?;
    }
    let mut invalid = large.clone();
    invalid.characters += 1;
    require(
        invalid.validate(&mut io).is_err(),
        "checkpoint scalar mismatch accepted",
    )?;
    require(
        large.append(&mut io, 0, 0, "x").is_err(),
        "noncontiguous append accepted",
    )?;
    let summary = large.finish(&mut io)?;
    let row = blocks::floor(
        &mut io,
        summary.root.as_ref(),
        &text_key(blocks::CHUNK_BYTES as u64 + 7, u64::MAX),
    )?
    .ok_or_else(|| fail("saved frontier floor absent"))?;
    require(
        offsets(&row.key)?.0 == blocks::CHUNK_BYTES as u64,
        "saved frontier floor differs",
    )?;
    // The next scalar at a byte boundary is four bytes: choosing a full raw
    // byte window would split UTF-8, and flushing append tails would vary roots.
    let content = format!(
        "{}🙂é\0{}",
        "x".repeat(blocks::CHUNK_BYTES - 1),
        "y".repeat(blocks::CHUNK_BYTES + 7)
    );
    let mut canonical_root = None;
    for grain in [4093usize, 65536, blocks::CHUNK_BYTES] {
        let mut builder = TextBuilder::default();
        let mut at = 0usize;
        while at < content.len() {
            let mut end = (at + grain).min(content.len());
            while !content.is_char_boundary(end) {
                end -= 1;
            }
            let (scalar, byte) = builder.offsets();
            builder.append(&mut io, scalar, byte, &content[at..end])?;
            if at == 0 {
                builder = serde_json::from_slice(
                    &serde_json::to_vec(&builder).map_err(|e| e.to_string())?,
                )
                .map_err(|e| e.to_string())?;
                builder.validate(&mut io)?;
            }
            at = end;
        }
        builder.validate(&mut io)?;
        let summary = builder.finish(&mut io)?;
        if let Some(prior) = &canonical_root {
            require(
                summary.root.as_ref() == Some(prior),
                "Unicode text root depends on append partition",
            )?;
        } else {
            canonical_root = summary.root;
        }
        require(
            builder
                .append(
                    &mut io,
                    content.chars().count() as u64,
                    content.len() as u64,
                    "",
                )
                .is_err(),
            "closed text builder accepted append",
        )?;
    }
    let mut bad = manifest.clone();
    bad.text.as_mut().unwrap().count += 1;
    require(
        text_page(&mut io, &bad, None).is_err(),
        "corrupt root summary accepted",
    )?;
    let root = manifest.text.as_ref().unwrap().digest.clone();
    io.0.get_mut(&root).unwrap().push(0);
    require(
        text_page(&mut io, &manifest, None).is_err(),
        "corrupt text body accepted",
    )?;
    let empty = assemble(TextBuilder::default().finish(&mut io)?, None)?;
    require(
        query_positions_page(&mut io, &empty, "a", None, 1)?
            .positions
            .is_empty(),
        "empty search differs",
    )?;
    Ok(
        serde_json::json!({"field_blocks":"passed", "cross_chunk_unicode":true,
        "short_and_trigram_positions":true,"resumed_text_frontier":true,"corrupt_reference_rejected":true}),
    )
}
