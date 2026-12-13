//! Merge two normal posting streams in their existing coordinate encoding.
//! A zero is quoted as 00 ff and the key ends in 00 00, before every
//! possible continuation. For equal keys the big-endian cut breaks the tie.
//! Thus byte comparison after validation is exactly Point order.
use super::*;

struct Head {
    entry: Entry,
    cut: u64,
    weight: usize,
}

impl Head {
    // Validate the entire next row even if the step ends before consuming it.
    // The ordinary decoder has already checked sizes and the page authority.
    fn read(entry: &Entry) -> Result<Self> {
        let (body, cut) = normal_parts(&entry.0)?;
        let mut escapes = 0;
        let mut invalid = body.last() == Some(&0);
        for bytes in body.windows(2) {
            let zero = bytes[0] == 0;
            escapes += usize::from(zero);
            invalid |= zero & (bytes[1] != 255);
        }
        if invalid {
            return Err(error("normal coordinate escape"));
        }
        let payload = normal_value_ref(&entry.1)?;
        let weight = 64 + (body.len() - escapes) + payload.map_or(0, <[u8]>::len);
        Ok(Self { entry: entry.clone(), cut, weight })
    }
}

// Walk a validated body backwards. Every encoded zero consumes its following
// ff, but a literal ff is also legal. Keep the length to distinguish short
// binary keys differing only in the number of leading zero bytes.
fn suffix(mut body: &[u8]) -> (usize, [u8; 32]) {
    let mut bytes = [0; 32];
    let mut at = bytes.len();
    while at != 0 && !body.is_empty() {
        let mut end = body.len() - 1;
        if end > 0 && body[end - 1] == 0 {
            end -= 1;
        }
        at -= 1;
        bytes[at] = body[end];
        body = &body[..end];
    }
    (at, bytes)
}

impl Merge {
    pub(super) fn normal_step<I: PageIo + ?Sized>(&mut self, io: &mut I) -> Result<bool> {
        let (mut a, mut b) = (MergeInput::default(), MergeInput::default());
        let mut left = a.normal(io, &self.left, || None::<&[u8]>, Head::read)?;
        let mut right = b.normal(io, &self.right, || None::<&[u8]>, Head::read)?;
        let mut rows = Vec::new();
        let mut weight = 0;
        let (mut left_after, mut right_after) = (None, None);
        let (mut lo, mut hi) = (self.output.min_cut, self.output.max_cut);
        let mut filter: [u8; FILTER_BYTES] = self.output.filter.as_slice().try_into()
            .map_err(|_| error("bad filter width"))?;
        let mut unset: u32 = filter.iter().map(|b| b.count_zeros()).sum();
        let mut previous = None;
        while rows.len() < BLOCK_ROWS * 4 && weight < MAX_ENTRY_WEIGHT * 4 {
            let take_left = match (&left, &right) {
                (None, None) => break,
                (Some(_), None) => true,
                (None, Some(_)) => false,
                (Some(l), Some(r)) => match l.entry.0.cmp(&r.entry.0) {
                    Ordering::Equal => return Err(error("duplicate posting cut across merge sources")),
                    order => order == Ordering::Less,
                },
            };
            let (head, input, run, after) = if take_left {
                (&mut left, &mut a, &self.left, &mut left_after)
            } else {
                (&mut right, &mut b, &self.right, &mut right_after)
            };
            let row = head.take().unwrap();
            let raw = row.entry.0.as_slice();
            *head = input.normal(io, run, || Some(raw), Head::read)?;
            *after = Some(rows.len());
            weight += row.weight;
            lo = lo.min(row.cut);
            hi = hi.max(row.cut);
            // Only emitted rows contribute stamp bits. Repeating an exact
            // suffix or adding bits to a full filter is idempotent.
            if unset != 0 {
                let key = suffix(&raw[..raw.len() - 10]);
                if previous != Some(key) {
                    for bit in stamp(&key.1[key.0..]) {
                        let mask = 1 << (bit % 8);
                        let byte = &mut filter[bit / 8];
                        if *byte & mask == 0 {
                            *byte |= mask;
                            unset -= 1;
                        }
                    }
                    previous = Some(key);
                }
            }
            rows.push(row.entry);
        }
        // No cursor, tentative metadata or retirement escapes a failed
        // lookahead. Preserve the ordinary page builder and write order.
        drop((a, b));
        let left_after = left_after.map(|i| rows[i].0.clone());
        let right_after = right_after.map(|i| rows[i].0.clone());
        self.output.min_cut = lo;
        self.output.max_cut = hi;
        self.output.filter.copy_from_slice(&filter);
        self.output.normal.add(io, rows)?;
        if let Some(key) = left_after {
            self.left.normal.retire_prefix(io, &key)?;
        }
        if let Some(key) = right_after {
            self.right.normal.retire_prefix(io, &key)?;
        }
        if left.is_none() != self.left.empty() || right.is_none() != self.right.empty() {
            return Err(error("retired prefix disagrees with merge cursor"));
        }
        Ok(self.left.empty() && self.right.empty())
    }
}
