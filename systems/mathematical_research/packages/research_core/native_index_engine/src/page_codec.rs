//! Canonical front-coded ordinary-page wire representation.
//!
//! This module is a child of `pages`: routing and page-size policy remain there.
//! V3 reconstructs the exact key/value and child-summary data, but its bytes and
//! hash domain are deliberately distinct from RHXMAP02. Decoding is not profile
//! admission, and legacy readers must never be silently handed these bytes.
use super::{check_key, check_value, validate_page, validate_root, Entry, Page, PageResult, Root};
use super::{MAX_HEIGHT, MAX_KEY_BYTES, MAX_PAGE_BYTES, MAX_VALUE_BYTES};

pub(super) const MAGIC: &[u8; 8] = b"RHXMAP03";
pub(super) const HASH_DOMAIN: &[u8] = b"rhx.mutable-ordered-page.v3\0";
pub(super) const HEADER_BYTES: usize = 22;
// Charge the fully expanded RHXMAP02 representation, including framing. This
// bounds repeated-value expansion as well as the number of allocated entries.
// Vec capacities/metadata and transient ownership have additional cost: this
// serialized-byte bound is neither a process-RSS guarantee nor the ordinary
// 16-KiB packing target. The caller applies that separate packing policy.
pub(super) const MAX_EXPANDED_BYTES: usize = MAX_PAGE_BYTES;
const CHILD_FIXED_BYTES: usize = 49;

fn fail(message: &str) -> String { format!("rhx front-coded page: {message}") }

fn add(left: usize, right: usize) -> PageResult<usize> {
    left.checked_add(right).ok_or_else(|| fail("size overflow"))
}

fn common_prefix(left: &[u8], right: &[u8]) -> usize {
    // Posting coordinates usually differ only after a long common scope.
    // Compare complete words without unaligned pointer access. Little-endian
    // significance puts the first differing byte in the low bits on all CPUs.
    let n = left.len().min(right.len());
    let mut i = 0;
    while n - i >= 8 {
        let x = u64::from_le_bytes(left[i..i + 8].try_into().unwrap());
        let y = u64::from_le_bytes(right[i..i + 8].try_into().unwrap());
        if x != y {
            return i + ((x ^ y).trailing_zeros() / 8) as usize;
        }
        i += 8;
    }
    while i < n && left[i] == right[i] { i += 1; }
    i
}

fn varint_bytes(value: usize) -> PageResult<usize> {
    let value = u32::try_from(value).map_err(|_| fail("length exceeds u32 framing"))?;
    Ok(if value == 0 { 1 } else { ((32 - value.leading_zeros()) as usize + 6) / 7 })
}

fn field_bytes(previous: &[u8], value: &[u8]) -> PageResult<usize> {
    let prefix = common_prefix(previous, value);
    let suffix = value.len() - prefix;
    add(add(varint_bytes(prefix)?, varint_bytes(suffix)?)?, suffix)
}

// Each admitted field is shorter than 2^21 bytes. With maximal prefix p and
// suffix s, V(s)<=3 and V(p)<=p+1, so s+V(p)+V(s)<=s+p+4. A V3 field therefore
// never exceeds its legacy u32-length-plus-full-bytes contribution. This is a
// framing property, not a production compression or physical-I/O measurement.

/// Exact contribution after the header, with this page's preceding row. Pass
/// None at each candidate page boundary; a row's compressed size is not global.
pub(super) fn leaf_entry_bytes(previous: Option<&Entry>, row: &Entry) -> PageResult<usize> {
    check_key(&row.0)?;
    check_value(&row.1)?;
    let (key, value) = previous.map_or((&[][..], &[][..]), |p| (&p.0[..], &p.1[..]));
    add(field_bytes(key, &row.0)?, field_bytes(value, &row.1)?)
}

/// Child first is relative to the preceding child's last; child last is
/// relative to its own first. All ID/digest/count/height bytes remain explicit.
pub(super) fn branch_child_bytes(previous: Option<&Root>, child: &Root) -> PageResult<usize> {
    validate_root(child)?;
    branch_fences_bytes(previous.map(|p| &p.last[..]), &child.first, &child.last)
}

/// Exact complete child contribution, INCLUDING its 49 fixed bytes, for packing
/// callers that already own the child summary but expose only its key fences.
pub(super) fn branch_fences_bytes(
    previous_last: Option<&[u8]>, first: &[u8], last: &[u8],
) -> PageResult<usize> {
    check_key(first)?;
    check_key(last)?;
    add(add(CHILD_FIXED_BYTES, field_bytes(previous_last.unwrap_or(&[]), first)?)?,
        field_bytes(first, last)?)
}

pub(super) fn expanded_bytes(page: &Page) -> PageResult<usize> {
    match page {
        Page::Leaf(rows) => rows.iter().try_fold(HEADER_BYTES, |size, row| {
            add(size, add(8, add(row.0.len(), row.1.len())?)?)
        }),
        Page::Branch { children, .. } => children.iter().try_fold(HEADER_BYTES, |size, child| {
            add(size, add(57, add(child.first.len(), child.last.len())?)?)
        }),
    }
}

/// Exact encoded length. This validates semantic shape and both hard byte
/// envelopes, but does not impose the caller's leaf/branch packing target.
pub(super) fn encoded_bytes(page: &Page) -> PageResult<usize> {
    validate_page(page)?;
    if expanded_bytes(page)? > MAX_EXPANDED_BYTES {
        return Err(fail("expanded page exceeds one-MiB envelope"));
    }
    let mut size = HEADER_BYTES;
    match page {
        Page::Leaf(rows) => {
            for (index, row) in rows.iter().enumerate() {
                size = add(size, leaf_entry_bytes(index.checked_sub(1).map(|i| &rows[i]), row)?)?;
            }
        }
        Page::Branch { children, .. } => {
            for (index, child) in children.iter().enumerate() {
                size = add(size, branch_child_bytes(index.checked_sub(1).map(|i| &children[i]), child)?)?;
            }
        }
    }
    if size > MAX_PAGE_BYTES { return Err(fail("encoded page exceeds one-MiB envelope")); }
    Ok(size)
}

fn put_varint(raw: &mut Vec<u8>, value: usize) -> PageResult<()> {
    let mut value = u32::try_from(value).map_err(|_| fail("length exceeds u32 framing"))?;
    while value >= 128 {
        raw.push((value as u8 & 127) | 128);
        value >>= 7;
    }
    raw.push(value as u8);
    Ok(())
}

fn put_field(raw: &mut Vec<u8>, previous: &[u8], value: &[u8]) -> PageResult<()> {
    let prefix = common_prefix(previous, value);
    put_varint(raw, prefix)?;
    put_varint(raw, value.len() - prefix)?;
    raw.extend_from_slice(&value[prefix..]);
    Ok(())
}

fn header(id: u64, height: u8, count: usize, expanded: usize) -> PageResult<Vec<u8>> {
    if id == 0 { return Err(fail("zero page ID")); }
    if expanded > MAX_EXPANDED_BYTES {
        return Err(fail("expanded page exceeds one-MiB envelope"));
    }
    let count = u32::try_from(count).map_err(|_| fail("entry count exceeds u32"))?;
    // Avoid a complete extra prefix comparison pass merely to reserve exactly
    // the final compressed length. Every field is no larger than its legacy
    // expanded framing; normal pages start with the ordinary target capacity.
    let mut raw = Vec::with_capacity(expanded.min(super::PAGE_TARGET_BYTES));
    raw.extend_from_slice(MAGIC);
    raw.extend_from_slice(&id.to_le_bytes());
    raw.extend_from_slice(&[u8::from(height != 0), height]);
    raw.extend_from_slice(&count.to_le_bytes());
    Ok(raw)
}

// Both the ordinary page builder and the normal merge supply validated rows
// and their exact expanded size. Reset both prefix bases at the page boundary.
pub(super) fn encode_leaf<'a>(
    id: u64,
    rows: impl ExactSizeIterator<Item = (&'a [u8], &'a [u8])>,
    expanded: usize,
) -> PageResult<Vec<u8>> {
    let mut raw = header(id, 0, rows.len(), expanded)?;
    let (mut key, mut value) = (&[][..], &[][..]);
    for (k, v) in rows {
        put_field(&mut raw, key, k)?;
        put_field(&mut raw, value, v)?;
        key = k;
        value = v;
    }
    if raw.len() > MAX_PAGE_BYTES { return Err(fail("encoded page exceeds one-MiB envelope")); }
    Ok(raw)
}

pub(super) fn encode(id: u64, page: &Page) -> PageResult<Vec<u8>> {
    if id == 0 { return Err(fail("zero page ID")); }
    validate_page(page)?;
    let expanded = expanded_bytes(page)?;
    match page {
        Page::Leaf(rows) => encode_leaf(id, rows.iter().map(|r| (&r.0[..], &r.1[..])), expanded),
        Page::Branch { children, height } => {
            let mut raw = header(id, *height, children.len(), expanded)?;
            let mut previous = &[][..];
            for child in children {
                raw.extend_from_slice(&child.id.to_le_bytes());
                raw.extend_from_slice(&child.digest);
                raw.extend_from_slice(&child.count.to_le_bytes());
                raw.push(child.height);
                put_field(&mut raw, previous, &child.first)?;
                put_field(&mut raw, &child.first, &child.last)?;
                previous = &child.last;
            }
            if raw.len() > MAX_PAGE_BYTES { return Err(fail("encoded page exceeds one-MiB envelope")); }
            Ok(raw)
        }
    }
}

struct Decoder<'a> {
    raw: &'a [u8],
    offset: usize,
    expanded: usize,
}
impl<'a> Decoder<'a> {
    fn take(&mut self, length: usize) -> PageResult<&'a [u8]> {
        let end = add(self.offset, length)?;
        let raw = self.raw.get(self.offset..end).ok_or_else(|| fail("truncated page"))?;
        self.offset = end;
        Ok(raw)
    }
    fn byte(&mut self) -> PageResult<u8> { Ok(self.take(1)?[0]) }
    fn u32(&mut self) -> PageResult<u32> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().map_err(|_| fail("u32 framing"))?))
    }
    fn u64(&mut self) -> PageResult<u64> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().map_err(|_| fail("u64 framing"))?))
    }
    fn varint(&mut self) -> PageResult<usize> {
        let mut value = 0u32;
        for index in 0..5 {
            let byte = self.byte()?;
            if index == 4 && byte & 0xf0 != 0 { return Err(fail("varint exceeds u32")); }
            value |= u32::from(byte & 127) << (7 * index);
            if byte & 128 == 0 {
                if index != 0 && byte == 0 { return Err(fail("nonminimal varint")); }
                return usize::try_from(value).map_err(|_| fail("length outside address space"));
            }
        }
        Err(fail("unterminated varint"))
    }
    fn charge(&mut self, length: usize) -> PageResult<()> {
        self.expanded = add(self.expanded, length)?;
        if self.expanded > MAX_EXPANDED_BYTES {
            return Err(fail("expanded page exceeds one-MiB envelope"));
        }
        Ok(())
    }
    #[inline]
    fn delta(&mut self, previous: &[u8], maximum: usize) -> PageResult<(usize, &'a [u8])> {
        // Most posting deltas have two single-byte lengths. Both varints are
        // canonical in that case. Keep the full decoder for all other frames.
        let (prefix, suffix_length) = match self.raw.get(self.offset..) {
            Some(&[p, s, ..]) if (p | s) < 128 => {
                self.offset += 2;
                (usize::from(p), usize::from(s))
            }
            _ => (self.varint()?, self.varint()?),
        };
        if prefix > previous.len() { return Err(fail("prefix exceeds preceding field")); }
        let length = add(prefix, suffix_length)?;
        if length > maximum { return Err(fail("expanded field exceeds its envelope")); }
        // Charge before allocating the expanded field; a short repeated-value
        // stream cannot force allocation beyond the bounded expanded page.
        self.charge(length)?;
        let suffix = self.take(suffix_length)?;
        if !suffix.is_empty() && previous.get(prefix) == suffix.first() {
            return Err(fail("prefix is not maximal"));
        }
        Ok((prefix, suffix))
    }
    fn field(&mut self, previous: &[u8], maximum: usize) -> PageResult<Vec<u8>> {
        let (prefix, suffix) = self.delta(previous, maximum)?;
        let mut value = Vec::with_capacity(prefix + suffix.len());
        value.extend_from_slice(&previous[..prefix]);
        value.extend_from_slice(suffix);
        Ok(value)
    }
}

fn header_reader(id: u64, raw: &[u8]) -> PageResult<(Decoder<'_>, u8, usize)> {
    if raw.len() < HEADER_BYTES || raw.len() > MAX_PAGE_BYTES || id == 0 {
        return Err(fail("invalid page ID or encoded envelope"));
    }
    let mut d = Decoder { raw, offset: 0, expanded: HEADER_BYTES };
    if d.take(8)? != MAGIC || d.u64()? != id { return Err(fail("magic or page ID mismatch")); }
    let kind = d.byte()?;
    let height = d.byte()?;
    let count = usize::try_from(d.u32()?).map_err(|_| fail("entry count outside address space"))?;
    let (minimum_encoded, minimum_expanded) = match (kind, height) {
        (0, 0) => (4, 8),
        (1, 1..=MAX_HEIGHT) => (CHILD_FIXED_BYTES + 4, 57),
        _ => return Err(fail("unknown page kind or inconsistent height")),
    };
    if count == 0 || count > (raw.len() - HEADER_BYTES) / minimum_encoded
        || count > (MAX_EXPANDED_BYTES - HEADER_BYTES) / minimum_expanded {
        return Err(fail("entry count exceeds encoded or expanded envelope"));
    }
    Ok((d, height, count))
}

// Only the probe's private selection may see these rows. A later field or
// fence can still reject the page. The parent checks packing and digest
// before returning any selection to the caller.
pub(super) fn scan_leaf(
    root: &Root, raw: &[u8], mut select: impl FnMut(&[u8], &[u8]),
) -> PageResult<usize> {
    let (mut d, height, count) = header_reader(root.id, raw)?;
    if height != 0 || root.height != 0 || root.count != count as u64 {
        return Err(fail("compact leaf summary differs"));
    }
    let mut key = Vec::new();
    let mut value = Vec::new();
    for i in 0..count {
        d.charge(8)?;
        let (prefix, suffix) = d.delta(&key, MAX_KEY_BYTES)?;
        // delta already verified a maximal prefix. The first differing
        // bytes now decide order, with None before any byte for a strict
        // prefix and None == None for a duplicate.
        if i != 0 && key.get(prefix) >= suffix.first() {
            return Err(fail("leaf keys are not strictly ordered"));
        }
        key.truncate(prefix);
        key.extend_from_slice(suffix);
        if i == 0 && key != root.first { return Err(fail("compact leaf first fence differs")); }
        let (prefix, suffix) = d.delta(&value, MAX_VALUE_BYTES)?;
        value.truncate(prefix);
        value.extend_from_slice(suffix);
        select(&key, &value);
    }
    if d.offset != raw.len() { return Err(fail("trailing page bytes")); }
    if key != root.last { return Err(fail("compact leaf last fence differs")); }
    Ok(d.expanded)
}

// The parent validates the reconstructed rows and obtains the complete
// summary from that same pass. No caller may use the unvalidated body.
pub(super) fn decode_body(id: u64, raw: &[u8]) -> PageResult<Page> {
    let (mut d, height, count) = header_reader(id, raw)?;
    let page = if height == 0 {
        let mut rows: Vec<Entry> = Vec::with_capacity(count);
        for _ in 0..count {
            d.charge(8)?;
            let (prior_key, prior_value) = rows.last()
                .map_or((&[][..], &[][..]), |row| (&row.0[..], &row.1[..]));
            let key = d.field(prior_key, MAX_KEY_BYTES)?;
            let value = d.field(prior_value, MAX_VALUE_BYTES)?;
            rows.push((key, value));
        }
        Page::Leaf(rows)
    } else {
        let mut children: Vec<Root> = Vec::with_capacity(count);
        for _ in 0..count {
            d.charge(57)?;
            let child_id = d.u64()?;
            let digest = d.take(32)?.try_into().map_err(|_| fail("digest framing"))?;
            let child_count = d.u64()?;
            let child_height = d.byte()?;
            let previous = children.last().map_or(&[][..], |child| &child.last[..]);
            let first = d.field(previous, MAX_KEY_BYTES)?;
            let last = d.field(&first, MAX_KEY_BYTES)?;
            children.push(Root { id: child_id, digest, count: child_count,
                height: child_height, first, last });
        }
        Page::Branch { height, children }
    };
    if d.offset != raw.len() { return Err(fail("trailing page bytes")); }
    Ok(page)
}

#[cfg(test)]
#[test]
fn prefix_word_and_tail_match_byte_oracle() {
    let source: Vec<u8> = (0..128).map(|i| (i * 173) as u8).collect();
    for offset in 0..8 {
        let left = &source[offset..];
        for i in 0..left.len() {
            let mut other = source.clone();
            other[i] = left[i] ^ (1 << (i % 8));
            other[..i].copy_from_slice(&left[..i]);
            assert_eq!(common_prefix(left, &other), i);
            assert_eq!(common_prefix(&other, left), i);
            assert_eq!(common_prefix(&left[..i], left), i);
        }
        assert_eq!(common_prefix(left, left), left.len());
    }
}

#[cfg(test)]
fn decode(id: u64, raw: &[u8]) -> PageResult<Page> {
    let page = decode_body(id, raw)?;
    validate_page(&page)?;
    Ok(page)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn leaf() -> Page {
        Page::Leaf(vec![
            (vec![], b"same-prefix-one".to_vec()),
            (vec![0, 0, 255], b"same-prefix-two".to_vec()),
            ("field:Straße".as_bytes().to_vec(), vec![0, 255, 0, 128]),
            ("field:Straßen".as_bytes().to_vec(), vec![0, 255, 0, 128]),
        ])
    }
    fn child(id: u64, first: &[u8], last: &[u8]) -> Root {
        Root { id, digest: [id as u8; 32], count: if first == last { 1 } else { 2 },
            first: first.to_vec(), last: last.to_vec(), height: 0 }
    }
    fn header(kind: u8, height: u8, count: u32) -> Vec<u8> {
        let mut raw = MAGIC.to_vec();
        raw.extend_from_slice(&7u64.to_le_bytes());
        raw.extend_from_slice(&[kind, height]);
        raw.extend_from_slice(&count.to_le_bytes());
        raw
    }

    #[test]
    fn front_coded_leaf_and_branch_roundtrip_and_sizes() {
        let branch = Page::Branch { height: 1, children: vec![
            child(1, b"shared-field:aaa", b"shared-field:abb"),
            child(2, b"shared-field:acc", b"shared-field:acc"),
            child(3, b"shared-field:add", b"shared-field:azz"),
        ] };
        for page in [leaf(), branch] {
            let raw = encode(7, &page).unwrap();
            assert_eq!(raw.len(), encoded_bytes(&page).unwrap());
            assert_eq!(decode(7, &raw).unwrap(), page);
            assert_eq!(encode(7, &decode(7, &raw).unwrap()).unwrap(), raw);
        }
        assert_ne!(HASH_DOMAIN, b"rhx.mutable-ordered-page.v2\0");
    }

    #[test]
    fn front_coded_sizes_reset_at_candidate_page_boundaries() {
        let rows = vec![(b"long-common-prefix-a".to_vec(), b"same-value-a".to_vec()),
            (b"long-common-prefix-b".to_vec(), b"same-value-b".to_vec())];
        assert!(leaf_entry_bytes(Some(&rows[0]), &rows[1]).unwrap()
            < leaf_entry_bytes(None, &rows[1]).unwrap());
        let a = child(1, b"common-prefix-a", b"common-prefix-b");
        let b = child(2, b"common-prefix-c", b"common-prefix-d");
        assert!(branch_child_bytes(Some(&a), &b).unwrap() < branch_child_bytes(None, &b).unwrap());
    }

    #[test]
    fn front_coded_long_prefix_bytes_are_smaller_without_zip() {
        let prefix = "project/Mission/projection/family/field/".repeat(20);
        let rows = (0..100).map(|index| (
            format!("{prefix}{index:06}").into_bytes(), b"true".to_vec()
        )).collect::<Vec<_>>();
        let page = Page::Leaf(rows);
        let encoded = encode(7, &page).unwrap();
        let expanded = expanded_bytes(&page).unwrap();
        assert_eq!(decode(7, &encoded).unwrap(), page);
        // Exact deterministic fixture bytes, not a production compression ratio.
        assert!(encoded.len() < expanded / 10);
        if let Page::Leaf(rows) = &page {
            let expected = rows.iter().enumerate().try_fold(HEADER_BYTES, |sum, (index, row)| {
                add(sum, leaf_entry_bytes(index.checked_sub(1).map(|i| &rows[i]), row)?)
            }).unwrap();
            assert_eq!(encoded.len(), expected);
        }
    }

    #[test]
    fn front_coded_branch_can_expand_beyond_the_encoded_packing_target() {
        let prefix = "shared-authenticated-scope/".repeat(8);
        let children = (0..256).map(|index| {
            let fence = format!("{prefix}{index:06}").into_bytes();
            child(index + 1, &fence, &fence)
        }).collect();
        let page = Page::Branch { height: 1, children };
        let raw = encode(7, &page).unwrap();
        assert!(expanded_bytes(&page).unwrap() > super::super::PAGE_TARGET_BYTES);
        assert!(raw.len() < super::super::PAGE_TARGET_BYTES);
        assert_eq!(decode(7, &raw).unwrap(), page);
    }

    #[test]
    fn front_coded_varints_roundtrip_at_each_width_boundary() {
        for value in [0, 1, 127, 128, 16_383, 16_384, 2_097_151,
            2_097_152, 268_435_455, 268_435_456, u32::MAX as usize] {
            let mut raw = Vec::new();
            put_varint(&mut raw, value).unwrap();
            assert_eq!(raw.len(), varint_bytes(value).unwrap());
            let mut decoder = Decoder { raw: &raw, offset: 0, expanded: 0 };
            assert_eq!(decoder.varint().unwrap(), value);
            assert_eq!(decoder.offset, raw.len());
        }
    }

    #[test]
    fn front_coded_scan_checks_order_at_single_and_multibyte_length_boundaries() {
        let mut keys = vec![vec![], vec![0], vec![255]];
        for length in [127, 128, 255] {
            let prefix = vec![7; length];
            keys.push(prefix.clone());
            for byte in [0, 1, 255] {
                let mut key = prefix.clone();
                key.push(byte);
                keys.push(key);
            }
        }
        for first in &keys {
            for last in &keys {
                // Construct even invalid pairs directly, since the ordinary
                // encoder refuses duplicate and descending keys.
                let mut raw = header(0, 0, 2);
                put_field(&mut raw, &[], first).unwrap();
                put_field(&mut raw, &[], b"x").unwrap();
                put_field(&mut raw, first, last).unwrap();
                put_field(&mut raw, b"x", b"x").unwrap();
                let root = Root { id: 7, height: 0, count: 2, first: first.clone(),
                    last: last.clone(), digest: super::super::digest(&raw) };
                let mut seen = Vec::new();
                let scan = scan_leaf(&root, &raw, |k, v| seen.push((k.to_vec(), v.to_vec())));
                assert_eq!(scan.is_ok(), first < last);
                if let Ok(size) = scan {
                    assert_eq!(seen, [(first.clone(), vec![b'x']), (last.clone(), vec![b'x'])]);
                    assert_eq!(size, HEADER_BYTES + 18 + first.len() + last.len());
                }
            }
        }
    }

    #[test]
    fn front_coded_rejects_nonminimal_varints_and_nonmaximal_prefixes() {
        let mut nonminimal = header(0, 0, 1);
        nonminimal.extend_from_slice(&[128, 0, 1, b'a', 0, 0]);
        assert!(decode(7, &nonminimal).unwrap_err().contains("nonminimal"));

        let mut nonmaximal = header(0, 0, 2);
        put_field(&mut nonmaximal, &[], b"aa").unwrap();
        put_field(&mut nonmaximal, &[], b"same").unwrap();
        nonmaximal.extend_from_slice(&[0, 2, b'a', b'b']);
        put_field(&mut nonmaximal, b"same", b"same").unwrap();
        assert!(decode(7, &nonmaximal).unwrap_err().contains("not maximal"));

        let mut overlong = header(0, 0, 1);
        overlong.extend_from_slice(&[255, 255, 255, 255, 16, 0, 0, 0]);
        assert!(decode(7, &overlong).unwrap_err().contains("exceeds u32"));
    }

    #[test]
    fn front_coded_rejects_malformed_frames_and_order() {
        let raw = encode(7, &leaf()).unwrap();
        for length in 0..raw.len() { assert!(decode(7, &raw[..length]).is_err()); }
        assert!(decode(8, &raw).is_err());
        assert!(decode(0, &raw).is_err());
        let mut trailing = raw.clone(); trailing.push(0);
        assert!(decode(7, &trailing).is_err());
        let mut legacy = raw.clone(); legacy[..8].copy_from_slice(b"RHXMAP02");
        assert!(decode(7, &legacy).is_err());
        for (offset, value) in [(16, 2), (17, 1)] {
            let mut invalid = raw.clone(); invalid[offset] = value;
            assert!(decode(7, &invalid).is_err());
        }
        for count in [0u32, u32::MAX] {
            let mut invalid = raw.clone(); invalid[18..22].copy_from_slice(&count.to_le_bytes());
            assert!(decode(7, &invalid).is_err());
        }
        let mut prefix = header(0, 0, 1);
        prefix.extend_from_slice(&[1, 0, 0, 0]);
        assert!(decode(7, &prefix).unwrap_err().contains("prefix exceeds"));
        let mut unordered = header(0, 0, 2);
        for key in [b"b", b"a"] {
            put_field(&mut unordered, &[], key).unwrap();
            put_field(&mut unordered, &[], &[]).unwrap();
        }
        assert!(decode(7, &unordered).is_err());
        let duplicate = Page::Leaf(vec![(b"a".to_vec(), vec![]), (b"a".to_vec(), vec![])]);
        assert!(encode(7, &duplicate).is_err());
        let branch = Page::Branch { height: 1,
            children: vec![child(1, b"a", b"b"), child(1, b"c", b"d")] };
        assert!(encode(7, &branch).is_err());
    }

    #[test]
    fn front_coded_enforces_expanded_and_field_limits_before_allocation() {
        let value = vec![1; 500_000];
        let mut raw = header(0, 0, 3);
        let mut previous: &[u8] = &[];
        for key in [b"a", b"b", b"c"] {
            put_field(&mut raw, &[], key).unwrap();
            put_field(&mut raw, previous, &value).unwrap();
            previous = &value;
        }
        assert!(raw.len() < MAX_PAGE_BYTES);
        assert!(decode(7, &raw).unwrap_err().contains("expanded page"));
        let page = Page::Leaf(vec![(b"a".to_vec(), value.clone()),
            (b"b".to_vec(), value.clone()), (b"c".to_vec(), value)]);
        assert!(encode(7, &page).unwrap_err().contains("expanded page"));
        for page in [Page::Leaf(vec![(vec![1; MAX_KEY_BYTES + 1], vec![])]),
            Page::Leaf(vec![(vec![], vec![1; MAX_VALUE_BYTES + 1])])] {
            assert!(encode(7, &page).is_err());
        }
        let maximum = Page::Leaf(vec![(vec![1; MAX_KEY_BYTES], vec![2; MAX_VALUE_BYTES])]);
        let raw = encode(7, &maximum).unwrap();
        assert_eq!(decode(7, &raw).unwrap(), maximum);

        let mut oversized_key = header(0, 0, 1);
        put_varint(&mut oversized_key, 0).unwrap();
        put_varint(&mut oversized_key, MAX_KEY_BYTES + 1).unwrap();
        oversized_key.extend_from_slice(&[0, 0]);
        assert!(decode(7, &oversized_key).unwrap_err().contains("expanded field"));
        let mut oversized_value = header(0, 0, 1);
        put_field(&mut oversized_value, &[], &[]).unwrap();
        put_varint(&mut oversized_value, 0).unwrap();
        put_varint(&mut oversized_value, MAX_VALUE_BYTES + 1).unwrap();
        assert!(decode(7, &oversized_value).unwrap_err().contains("expanded field"));
    }
}
