//! Merge two normal posting streams in their existing coordinate encoding.
//! A zero is quoted as 00 ff and the key ends in 00 00, before every
//! possible continuation. For equal keys the big-endian cut breaks the tie.
//! Thus byte comparison after validation is exactly Point order.
use super::*;

struct Head {
    index: usize,
    cut: u64,
    weight: usize,
}

// One high bit per zero byte. The low seven bits plus 127 never carry
// into the next byte, including for literal ff and runs of zeroes.
fn zeros(word: u64) -> u64 {
    const LOW: u64 = 0x7f7f7f7f7f7f7f7f;
    !(((word & LOW) + LOW) | word | LOW)
}

fn logical_len(body: &[u8]) -> Result<usize> {
    let mut i = 0;
    let mut escapes = 0;
    let mut invalid = 0;
    while body.len() - i > 8 {
        let left = u64::from_le_bytes(body[i..i + 8].try_into().unwrap());
        let next = u64::from_le_bytes(body[i + 1..i + 9].try_into().unwrap());
        let zero = zeros(left);
        escapes += zero.count_ones() as usize;
        invalid |= zero & !zeros(!next);
        i += 8;
    }
    if invalid != 0 || body.last() == Some(&0) {
        return Err(error("normal coordinate escape"));
    }
    for pair in body[i..].windows(2) {
        if pair[0] == 0 {
            if pair[1] != 255 { return Err(error("normal coordinate escape")); }
            escapes += 1;
        }
    }
    Ok(body.len() - escapes)
}

impl Head {
    // Validate the entire next row even if the step ends before consuming it.
    // The ordinary decoder has already checked sizes and the page authority.
    fn read(rows: &pages::MergeRows, index: usize) -> Result<Self> {
        let (key, value) = rows.get(index);
        let (body, cut) = normal_parts(key)?;
        let length = logical_len(body)?;
        let payload = normal_value_ref(value)?;
        let weight = 64 + length + payload.map_or(0, <[u8]>::len);
        Ok(Self { index, cut, weight })
    }
}

#[test]
fn word_escape_check_agrees_with_point_decoder_at_every_offset() {
    for fill in [0, 1, 127, 128, 254, 255] {
        let key = [vec![fill; 13], vec![0, 255, 0, 0, 255, 1, 255, 0], vec![fill; 11]].concat();
        let mut raw = coordinate(&key, 300).unwrap();
        let n = raw.len() - 10;
        assert_eq!(logical_len(&raw[..n]).unwrap(), key.len());
        for i in 0..n {
            let prior = raw[i];
            for b in [0, 1, 2, 127, 128, 129, 254, 255] {
                raw[i] = b;
                assert_eq!(logical_len(&raw[..n]), normal_point(&raw).map(|p| p.key.len()));
            }
            raw[i] = prior;
        }
    }
}

#[derive(Default)]
struct Input {
    available: std::ops::Range<usize>,
}

impl Input {
    fn next<I: PageIo + ?Sized>(
        &mut self,
        io: &mut I,
        run: &Run,
        rows: &mut pages::MergeRows,
        previous: Option<usize>,
    ) -> Result<Option<Head>> {
        if let Some(index) = self.available.next() {
            return Head::read(rows, index).map(Some);
        }
        let after = previous.map(|i| rows.get(i).0).or(run.normal.after.as_deref());
        let roots = &run.normal.roots;
        let at = after.map_or(0, |k| roots.partition_point(|r| r.last.as_slice() <= k));
        let Some(root) = roots.get(at) else { return Ok(None) };
        let bound = after.map(<[u8]>::to_vec);
        self.available = rows.suffix(io, root, bound.as_deref())?;
        let index = self.available.next().ok_or_else(|| error("missing merge row"))?;
        Head::read(rows, index).map(Some)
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
    pub(super) fn normal_step<I: PageIo + ?Sized>(
        &mut self,
        io: &mut I,
        mut recovery: Option<&mut identity::Recovery>,
    ) -> Result<bool> {
        // One bounded step, plus at most one partially consumed first leaf
        // and one lookahead leaf per input. Never hold a full run here.
        let mut rows = pages::MergeRows::default();
        let (mut a, mut b) = (Input::default(), Input::default());
        let mut left = a.next(io, &self.left, &mut rows, None)?;
        let mut right = b.next(io, &self.right, &mut rows, None)?;
        let mut order = Vec::with_capacity(BLOCK_ROWS * 4);
        let mut weight = 0;
        let (mut left_after, mut right_after) = (None, None);
        let (mut lo, mut hi) = (self.output.min_cut, self.output.max_cut);
        let mut filter: [u8; FILTER_BYTES] = self.output.filter.as_slice().try_into()
            .map_err(|_| error("bad filter width"))?;
        let mut unset: u32 = filter.iter().map(|b| b.count_zeros()).sum();
        let mut previous = None;
        while order.len() < BLOCK_ROWS * 4 && weight < MAX_ENTRY_WEIGHT * 4 {
            let take_left = match (&left, &right) {
                (None, None) => break,
                (Some(_), None) => true,
                (None, Some(_)) => false,
                (Some(l), Some(r)) => match rows.get(l.index).0.cmp(rows.get(r.index).0) {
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
            if self.output.covered && !run.covered {
                self.output.covered = recovery.as_mut()
                    .is_some_and(|r| r.account(rows.get(row.index).0));
            }
            *head = input.next(io, run, &mut rows, Some(row.index))?;
            *after = Some(row.index);
            weight += row.weight;
            lo = lo.min(row.cut);
            hi = hi.max(row.cut);
            // Only emitted rows contribute stamp bits. Repeating an exact
            // suffix or adding bits to a full filter is idempotent.
            if unset != 0 || self.output.hint.is_some() {
                let raw = rows.get(row.index).0;
                let key = suffix(&raw[..raw.len() - 10]);
                if previous != Some(key) {
                    let full = full_stamp(&key.1[key.0..]);
                    if let Some(bits) = &mut self.output.hint {
                        bits.add(full);
                    }
                    for bit in persisted_stamp(full) {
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
            order.push(row.index);
        }
        // No cursor, tentative metadata or retirement escapes a failed
        // lookahead. Preserve the ordinary page builder and write order.
        self.output.min_cut = lo;
        self.output.max_cut = hi;
        self.output.filter.copy_from_slice(&filter);
        let mut remaining = order.as_slice();
        while !remaining.is_empty() {
            let (leaf, used) = rows.write_next(io, remaining)?;
            self.output.normal.push(io, leaf)?;
            remaining = &remaining[used..];
        }
        if let Some(index) = left_after {
            self.left.normal.retire_prefix(io, rows.get(index).0)?;
        }
        if let Some(index) = right_after {
            self.right.normal.retire_prefix(io, rows.get(index).0)?;
        }
        if left.is_none() != self.left.empty() || right.is_none() != self.right.empty() {
            return Err(error("retired prefix disagrees with merge cursor"));
        }
        Ok(self.left.empty() && self.right.empty())
    }
}
