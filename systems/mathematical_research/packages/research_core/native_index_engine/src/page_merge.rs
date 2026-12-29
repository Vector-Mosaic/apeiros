//! The normal posting merge keeps one bounded step of authenticated input.
//! References are indices, so growing the two shared vectors never invalidates
//! an outstanding lookahead. No staged writes occur while reading input.
use super::*;
use std::ops::Range;

#[derive(Default)]
pub(crate) struct MergeRows {
    bytes: Vec<u8>,
    offsets: Vec<(usize, usize, usize)>,
}

impl MergeRows {
    fn push(&mut self, key: &[u8], value: &[u8]) {
        let start = self.bytes.len();
        self.bytes.extend_from_slice(key);
        self.bytes.extend_from_slice(value);
        self.offsets.push((start, start + key.len(), self.bytes.len()));
    }

    pub(crate) fn get(&self, row: usize) -> (&[u8], &[u8]) {
        let (start, mid, end) = self.offsets[row];
        (&self.bytes[start..mid], &self.bytes[mid..end])
    }

    // Decode each key and value in the scanner's scratch buffers. Retain
    // the reconstructed bytes together instead of allocating two vectors
    // per row, populating the writer cache and then cloning each entry.
    pub(super) fn scan(&mut self, root: &Root, raw: &[u8]) -> PageResult<usize> {
        let start = (self.bytes.len(), self.offsets.len());
        let result = codec::scan_leaf(root, raw, |key, value| self.push(key, value));
        match result {
            Ok(expanded) if page_size_allowed(expanded, root.count as usize, true)
                && digest(raw) == root.digest => Ok(expanded),
            _ => {
                self.bytes.truncate(start.0);
                self.offsets.truncate(start.1);
                // Preserve the ordinary decoder's precise corruption errors,
                // including when an earlier fence concealed a later defect.
                let (_, actual) = decode(root.id, raw)?;
                if actual != *root {
                    return Err(fail("loaded page differs from its entire child/root summary"));
                }
                Err(fail("compact merge scan differs from the complete decoder"))
            }
        }
    }

    // Load exactly the successor leaf visited by leaf_suffix. Branches still
    // admit normal mutable cache entries, including for prefix retirement.
    pub(crate) fn suffix<I: PageIo + ?Sized>(
        &mut self, io: &mut I, root: &Root, after: Option<&[u8]>,
    ) -> PageResult<Range<usize>> {
        if root.height != 0 {
            let page = load_shared(io, root)?;
            let Page::Branch { children, .. } = page.as_ref() else {
                return Err(fail("merge branch differs"));
            };
            let at = after.map_or(0, |k| children.partition_point(|c| c.last.as_slice() <= k));
            let child = children.get(at).ok_or_else(|| fail("missing selected leaf suffix"))?;
            return self.suffix(io, child, after);
        }
        let begin = self.offsets.len();
        match load_for_use(io, root, Use::Merge(self))? {
            Loaded::Merged => (),
            Loaded::Full(page) => {
                // Cache hit or an older still-readable physical encoding.
                let Page::Leaf(rows) = page.as_ref() else { return Err(fail("merge leaf differs")); };
                for (key, value) in rows { self.push(key, value); }
            }
            Loaded::Interior(_) | Loaded::Selected(_) => unreachable!("merge leaf started a predecessor lookup"),
        }
        let skip = after.map_or(0, |k| self.offsets[begin..].partition_point(
            |&(start, mid, _)| &self.bytes[start..mid] <= k));
        let at = begin + skip;
        if at == self.offsets.len() { return Err(fail("empty selected leaf suffix")); }
        Ok(at..self.offsets.len())
    }

    // Match Forest::add and bulk_leaf's expanded-byte partition. Validate
    // the output order before allocation, then borrow the selected rows
    // directly into the same canonical encoder as every other compact leaf.
    pub(crate) fn write_next<I: PageIo + ?Sized>(
        &self, io: &mut I, order: &[usize],
    ) -> PageResult<(Root, usize)> {
        if order.is_empty() || io.page_format() != PageFormat::CompactV3 {
            return Err(fail("compact merge leaf needs compact rows"));
        }
        let mut expanded = PAGE_HEADER_BYTES;
        let mut count = 0;
        let mut last = None;
        for &index in order {
            let (key, value) = self.get(index);
            check_key(key)?;
            check_value(value)?;
            let next = expanded + 8 + key.len() + value.len();
            if count > 0 && next > PAGE_TARGET_BYTES { break; }
            if last.is_some_and(|prior: &[u8]| prior >= key) {
                return Err(fail("leaf keys are not strictly ordered"));
            }
            last = Some(key);
            expanded = next;
            count += 1;
        }
        if !page_size_allowed(expanded, count, true) {
            return Err(fail("bulk leaf exceeds its page envelope"));
        }
        let id = io.allocate()?;
        let rows = order[..count].iter().map(|&i| self.get(i));
        let raw = codec::encode_leaf(id, rows, expanded)?;
        let root = Root {
            id, height: 0, count: count as u64, digest: digest(&raw),
            first: self.get(order[0]).0.to_vec(), last: last.unwrap().to_vec(),
        };
        io.put(id, raw)?;
        Ok((root, count))
    }
}
