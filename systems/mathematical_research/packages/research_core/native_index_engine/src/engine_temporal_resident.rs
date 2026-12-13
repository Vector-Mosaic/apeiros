//! One cut's transient term-owner membership plan. Tuple order is the
//! prefix-free BLOB order in plan::pair. This holds no catalogue authority.
use super::{Result, temporal};
use std::collections::{BTreeMap, BTreeSet, btree_map::Entry};

// Match the writer's compact owner budget and ordered edit entry bound.
// These account for a separate, callback-local working set. A larger cut
// uses the ordinary TEMP plan without reducing its scientific scope.
const BYTES: usize = 32 * 1024 * 1024;
const ENTRIES: usize = 32_768;
type Key = (Vec<u8>, Vec<u8>);
type Hash = [u8; 32];
type Values = (Option<Hash>, Option<Hash>);

#[derive(Default)]
pub(super) struct Rows {
    rows: BTreeMap<Key, Values>,
    charge: usize,
}

impl Rows {
    pub(super) fn charge(&self) -> usize {
        self.charge
    }

    // Charge the two owned byte buffers, typed row, output change, term
    // number and alias lookup, plus headroom for map slots. Each new key
    // could denote a distinct term. The separate entry bound also limits
    // tree overhead. This is a residency allowance, not an RSS estimate.
    fn next_charge(&self, term: &Vec<u8>, owner: &[u8]) -> Option<usize> {
        const FIXED: usize = 3 * size_of::<(Key, Values)>()
            + size_of::<temporal::Change>() + 4 * size_of::<u64>();
        self.charge.checked_add(FIXED)?.checked_add(term.capacity())?.checked_add(owner.len())
    }

    // Hand the unchanged incoming key back on overflow. The caller drains
    // every accepted row through the original SQL owner before that key.
    pub(super) fn push(
        &mut self,
        term: Vec<u8>,
        owner: &[u8],
        expected: Option<Hash>,
        new: Option<Hash>,
    ) -> Result<Option<Vec<u8>>> {
        let Some(charge) = self.next_charge(&term, owner)
            .filter(|n| *n <= BYTES && self.rows.len() < ENTRIES)
        else {
            return Ok(Some(term));
        };
        let Entry::Vacant(slot) = self.rows.entry((term, owner.to_vec())) else {
            return Err("duplicate temporal term-owner transition".into());
        };
        slot.insert((expected, new));
        self.charge = charge;
        Ok(None)
    }

    pub(super) fn drain(
        self,
        mut spill: impl FnMut(&[u8], &[u8], Option<Hash>, Option<Hash>) -> Result<()>,
    ) -> Result<()> {
        for ((term, owner), (expected, new)) in self.rows {
            spill(&term, &owner, expected, new)?;
        }
        Ok(())
    }

    // Exactly one selection per term. A predecessor requirement from any
    // owner is binding, including when a later owner supplies it.
    pub(super) fn terms(&self) -> impl Iterator<Item = (Vec<u8>, bool)> + '_ {
        let mut rows = self.rows.iter().peekable();
        std::iter::from_fn(move || {
            let ((term, _), (expected, _)) = rows.next()?;
            let mut required = expected.is_some();
            while let Some((_, (expected, _))) = rows.next_if(|((key, _), _)| key == term) {
                required |= expected.is_some();
            }
            Some((term.clone(), required))
        })
    }

    pub(super) fn changes(self, ids: Assignments) -> Result<Vec<temporal::Change>> {
        let mut ids = ids.ordered.into_iter();
        let mut changes = Vec::with_capacity(self.rows.len());
        let mut previous = None;
        let mut id = 0;
        for ((term, owner), (expected, new)) in self.rows {
            if previous.as_ref() != Some(&term) {
                id = ids.next().ok_or("planned term ID absent")?;
                previous = Some(term);
            }
            changes.push(temporal::Change { term: id, owner, expected, new });
        }
        if ids.next().is_some() {
            return Err("extra planned term ID".into());
        }
        // SQL DELTA keys are the big-endian ID followed by the raw owner.
        // IDs need not follow the lexical order of their terms.
        changes.sort_unstable_by(|a, b| a.term.cmp(&b.term).then_with(|| a.owner.cmp(&b.owner)));
        Ok(changes)
    }
}

#[derive(Default)]
pub(super) struct Assignments {
    ordered: Vec<u64>,
    seen: BTreeSet<u64>,
}

impl Assignments {
    pub(super) fn len(&self) -> usize {
        self.ordered.len()
    }

    pub(super) fn bind(&mut self, id: u64) -> Result<()> {
        // Terms arrive once in strictly increasing byte order, so a repeated
        // ID necessarily aliases two distinct selected terms.
        if !self.seen.insert(id) {
            return Err("temporal catalogue aliases selected terms".into());
        }
        self.ordered.push(id);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::super::{decode_values, pair, unpair, values};

    #[test]
    fn terms_predecessors_and_deltas_match_sql_blob_order() {
        let mut rows = Rows::default();
        let mut sql = BTreeMap::new();
        for (term, owner, before, after) in [
            (&b"t\0\xff"[..], &b"abc"[..], Some([8; 32]), Some([9; 32])),
            (b"t", b"o\0b", Some([4; 32]), None),
            (b"t\0", b"o\xff", None, Some([2; 32])),
            (b"t", b"o", None, Some([3; 32])),
            (b"t", b"o\0", None, Some([1; 32])),
            (b"t\0\xff", b"a", None, Some([7; 32])),
        ] {
            assert!(rows.push(term.to_vec(), owner, before, after).unwrap().is_none());
            sql.insert(pair(term, owner), values(before, after));
        }
        assert_eq!(rows.terms().collect::<Vec<_>>(), [
            (b"t".to_vec(), true),
            (b"t\0".to_vec(), false),
            (b"t\0\xff".to_vec(), true),
        ]);
        let mut assigned = Assignments::default();
        let keys = [(b"t".to_vec(), 257u64), (b"t\0".to_vec(), 256),
            (b"t\0\xff".to_vec(), 1)];
        for (_, id) in &keys {
            assigned.bind(*id).unwrap();
        }
        let by_term = BTreeMap::from(keys);
        let mut delta = BTreeMap::new();
        for (key, value) in sql {
            let (term, owner) = unpair(&key).unwrap();
            let mut key = by_term[&term].to_be_bytes().to_vec();
            key.extend_from_slice(&owner);
            delta.insert(key, decode_values(&value).unwrap());
        }
        let changes = rows.changes(assigned).unwrap();
        assert_eq!(changes.len(), delta.len());
        for (row, (key, expected)) in changes.iter().zip(delta) {
            assert_eq!(row.term.to_be_bytes(), key[..8]);
            assert_eq!(row.owner, key[8..]);
            assert_eq!((row.expected, row.new), expected);
        }
    }

    #[test]
    fn duplicates_aliases_and_partial_assignments_fail_closed() {
        let mut rows = Rows::default();
        let none = rows.push(vec![2], b"owner", Some([1; 32]), None).unwrap();
        assert!(none.is_none());
        assert!(rows.push(vec![2], b"owner", Some([1; 32]), None).is_err());
        assert!(rows.push(vec![2], b"owner", None, Some([2; 32])).is_err());
        assert!(rows.changes(Assignments::default()).is_err());
        let mut ids = Assignments::default();
        for id in 1..=512 {
            ids.bind(id).unwrap();
        }
        assert!(ids.bind(1).is_err());
        assert!(Rows::default().changes(ids).is_err());
        assert!(Rows::default().changes(Assignments::default()).unwrap().is_empty());
    }

    #[test]
    fn capacity_and_entry_fallback_preserve_every_prefix_row_and_rejected_key() {
        for owner_size in [1, crate::temporal_codec::MAX_OWNER_BYTES] {
            let owner = vec![0; owner_size];
            let mut rows = Rows::default();
            let mut accepted = 0;
            loop {
                let key = (accepted as u64).to_be_bytes().to_vec();
                let charge = rows.charge();
                if let Some(rejected) = rows.push(key.clone(), &owner, None, Some([4; 32])).unwrap() {
                    assert_eq!(rejected, key);
                    assert_eq!(rows.charge(), charge);
                    break;
                }
                assert!(rows.charge() <= BYTES);
                accepted += 1;
                assert!(accepted <= ENTRIES);
            }
            if owner_size == 1 {
                assert_eq!(accepted, ENTRIES);
            } else {
                assert!(accepted > 0 && accepted < ENTRIES);
            }
            let mut n = 0;
            rows.drain(|k, o, before, after| {
                assert_eq!(k, (n as u64).to_be_bytes());
                assert_eq!(o, owner);
                assert_eq!(before, None);
                assert_eq!(after, Some([4; 32]));
                n += 1;
                Ok(())
            }).unwrap();
            assert_eq!(n, accepted);
        }
    }
}
