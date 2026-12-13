//! Current-at-each-cut changes over the sealed old temporal tree. The current
//! catalogues keep their normal authenticated, append-only dictionaries.
//! A post-base term or owner ID cannot occur in a valid frozen base page.
use super::*;
use crate::posting_segments::Segments;
use crate::temporal_codec::MAX_OWNER_BYTES;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(in crate::engine) struct PostingHistory {
    pub(in crate::engine) base_cut: u64,
    base_next_owner: u64,
    base_next_term: u64,
    pub(in crate::engine) changes: Segments,
}

pub(super) fn bind(state: &mut TemporalState, base_cut: u64, first_cut: u64) -> Result<()> {
    if state.posting_segments.is_some()
        || state.tree.latest_cut != first_cut
        || !(first_cut == base_cut || base_cut.checked_add(1) == Some(first_cut))
        || state.next_term == 0
        || state.compact.owners.next_id == 0
    {
        return Err(
            "temporal posting segment basis differs from its scientific cut or catalogue".into(),
        );
    }
    state.posting_segments = Some(PostingHistory {
        base_cut,
        base_next_owner: state.compact.owners.next_id,
        base_next_term: state.next_term,
        changes: Segments::new(first_cut),
    });
    Ok(())
}

impl PostingHistory {
    pub(super) fn check(&self, state: &TemporalState) -> Result<()> {
        if self.base_cut > self.changes.base_cut()
            || self.changes.base_cut() > self.base_cut.saturating_add(1)
            || self.changes.latest_cut() != state.tree.latest_cut
            || self.base_next_owner == 0
            || self.base_next_owner > state.compact.owners.next_id
            || self.base_next_term == 0
            || self.base_next_term > state.next_term
        {
            return Err(
                "temporal posting segment horizon or frozen allocation boundary differs".into(),
            );
        }
        Ok(())
    }
}

fn key(term: u64, owner: &[u8]) -> Result<Vec<u8>> {
    if term == 0 || owner.len() > MAX_OWNER_BYTES {
        return Err("invalid temporal posting key".into());
    }
    let mut k = Vec::with_capacity(8 + owner.len());
    k.extend(term.to_be_bytes());
    k.extend(owner);
    Ok(k)
}
fn posting_digest(owner: &[u8], v: &[u8]) -> Result<[u8; 32]> {
    if v.len() != 32 || owner.is_empty() || owner.len() > MAX_OWNER_BYTES {
        return Err("temporal posting row shape differs".into());
    }
    Ok(v.try_into().unwrap())
}
fn row(term: u64, owner: &[u8], v: &[u8]) -> Result<temporal::Row> {
    Ok(temporal::Row {
        term,
        owner: owner.to_vec(),
        value: posting_digest(owner, v)?,
    })
}

pub(super) struct Reader<'a, I: OwnerKeyIo + ?Sized> {
    old: temporal::ReadSession<'a, I>,
    history: Option<&'a PostingHistory>,
    cut: u64,
}
impl<'a, I: OwnerKeyIo + ?Sized> Reader<'a, I> {
    pub(super) fn new(
        io: &'a mut I,
        tree: &temporal::Tree,
        history: Option<&'a PostingHistory>,
        cut: u64,
    ) -> Result<Self> {
        if cut > tree.latest_cut {
            return Err("temporal read exceeds scientific horizon".into());
        }
        let selected = history.filter(|h| cut > h.base_cut);
        let old_cut = selected.map_or(cut, |h| h.base_cut);
        Ok(Self {
            old: temporal::ReadSession::new(io, tree, old_cut)?,
            history: selected,
            cut,
        })
    }
    pub(super) fn get(&mut self, term: u64, owner: &[u8]) -> Result<Option<temporal::Row>> {
        if let Some(history) = self.history {
            let k = key(term, owner)?;
            if let Some(v) = history.changes.selection(self.old.io()?, &k, self.cut)? {
                return v.map(|v| row(term, owner, &v)).transpose();
            }
            if term >= history.base_next_term {
                return Ok(None);
            }
        }
        self.old.get(term, owner)
    }
    pub(super) fn seek(
        &mut self,
        term: u64,
        lower: Option<&[u8]>,
        strict: bool,
    ) -> Result<Option<temporal::Row>> {
        let Some(history) = self.history else {
            return self.old.seek(term, lower, strict);
        };
        if lower.is_some_and(|k| k.len() > MAX_OWNER_BYTES) {
            return Err("temporal range exceeds owner envelope".into());
        }
        let mut lower = lower.map(<[u8]>::to_vec);
        let mut strict = strict;
        loop {
            let bound = key(term, lower.as_deref().unwrap_or(&[]))?;
            let candidate = history.changes.seek_overlay(
                self.old.io()?,
                Some(&bound),
                false,
                strict,
                self.cut,
            )?;
            let entry = match candidate {
                Some((k, v)) if k.starts_with(&term.to_be_bytes()) => {
                    if k.len() <= 8
                        || k.len() > 8 + MAX_OWNER_BYTES
                        || k < bound
                        || (strict && k == bound)
                    {
                        return Err("temporal posting cursor failed to advance".into());
                    }
                    Some((k[8..].to_vec(), v))
                }
                _ => None,
            };
            let base = if term >= history.base_next_term {
                None
            } else {
                self.old.seek(term, lower.as_deref(), strict)?
            };
            match (entry, base) {
                (None, b) => return Ok(b),
                (Some((o, _)), Some(b)) if b.owner < o => return Ok(Some(b)),
                (Some((o, Some(value))), _) => return row(term, &o, &value).map(Some),
                (Some((o, None)), _) => {
                    lower = Some(o);
                    strict = true;
                }
            }
        }
    }
    pub(super) fn io(&mut self) -> Result<&mut I> {
        self.old.io()
    }
    pub(super) fn finish(self) -> Result<u64> {
        self.old.finish()
    }
}

pub(super) fn write(
    view: &mut View<'_>,
    state: &mut TemporalState,
    history: &mut PostingHistory,
    cut: u64,
    mut cursor: plan::DeltaCursor,
    prior_next_term: u64,
    prior_next_owner: u64,
) -> Result<()> {
    let previous = state.tree.latest_cut;
    if cut
        != previous
            .checked_add(1)
            .ok_or("temporal posting cut overflow")?
        || history.changes.latest_cut() != previous
    {
        return Err(
            "temporal posting change does not advance the exact scientific predecessor".into(),
        );
    }
    let base_cut = history.base_cut;
    let mut io = KeyView {
        view,
        keys: &mut state.owner_keys,
        compact: &mut state.compact,
        cache: ReadCache::for_writer(),
        terms: state.terms.as_ref(),
        targets: state.targets.as_ref(),
    };
    let tree = &state.tree;
    apply_changes(
        &mut io,
        &mut history.changes,
        cut,
        |io| {
            let Some(c) = cursor.next()? else {
                return Ok(None);
            };
            let owner_id = io.owner_id(&temporal::owner_key_digest(&c.owner))?;
            if io.owner_key(owner_id)? != c.owner {
                return Err("temporal owner catalogue identity differs".into());
            }
            for digest in c.expected.iter().chain(c.new.iter()) {
                let id = io.value_id(c.term, digest)?;
                if io.value_hash(c.term, id)? != *digest {
                    return Err("temporal term/value types or custody differ".into());
                }
            }
            let scope = if c.term >= prior_next_term || owner_id.0 >= prior_next_owner {
                // Each predecessor posting needed both of its dictionary IDs.
                // An ID allocated by this very plan proves predecessor absence
                // across both the mutable segments and the sealed base.
                io.view.count("temporal_predecessor_absent_new_identity", 1);
                Scope::Fresh
            } else if c.term >= history.base_next_term || owner_id.0 >= history.base_next_owner {
                Scope::Segments
            } else {
                Scope::Both
            };
            Ok(Some((c, scope)))
        },
        |io, c| {
            Ok(temporal::get_at(io, tree, base_cut, c.term, &c.owner)?
                .0
                .map(|r| r.value))
        },
    )?;
    state.tree.latest_cut = cut;
    Ok(())
}

#[derive(Clone, Copy, PartialEq)]
enum Scope {
    Fresh,
    Segments,
    Both,
}

fn checked(
    k: Vec<u8>,
    c: temporal::Change,
    actual: Option<[u8; 32]>,
) -> Result<(Vec<u8>, Option<Vec<u8>>)> {
    if actual != c.expected || c.expected == c.new {
        return Err("temporal posting preimage mismatch or ineffective duplicate".into());
    }
    Ok((k, c.new.map(|v| v.to_vec())))
}

// A staged predecessor check owns no page or merge cursor after returning.
// The next batch uses the then-current frontier at the same scientific cut.
// The key budget includes the duplicate owner bytes in the assembled key,
// plus at most one maximum-width change. The digest buffers are fixed-width.
fn apply_changes<I: PageIo + ?Sized>(
    io: &mut I,
    changes: &mut Segments,
    cut: u64,
    mut next: impl FnMut(&mut I) -> Result<Option<(temporal::Change, Scope)>>,
    mut frozen: impl FnMut(&mut I, &temporal::Change) -> Result<Option<[u8; 32]>>,
) -> Result<()> {
    let previous = changes.latest_cut();
    let mut ready = std::collections::VecDeque::new();
    let mut done = false;
    changes.apply_sorted(io, cut, |io, seen| {
        if !ready.is_empty() || done {
            return Ok(ready.pop_front());
        }
        let mut batch = Vec::new();
        let mut bytes = 0;
        while batch.len() < crate::posting_segments::LOOKUP_BATCH_KEYS && bytes < 1024 * 1024 {
            let Some((c, scope)) = next(io)? else {
                done = true;
                break;
            };
            let k = key(c.term, &c.owner)?;
            if scope == Scope::Fresh && batch.is_empty() {
                return checked(k, c, None).map(Some);
            }
            bytes += k.len() + c.owner.len();
            batch.push((k, c, scope));
        }
        if batch.is_empty() {
            return Ok(None);
        }
        let probes = batch
            .iter()
            .filter(|r| r.2 != Scope::Fresh)
            .map(|r| r.0.as_slice())
            .collect::<Vec<_>>();
        let mut found = Vec::with_capacity(probes.len());
        seen.selections(io, &probes, previous, |k, selected| {
            if probes.get(found.len()) != Some(&k) {
                return Err("temporal overlay key mismatch".into());
            }
            // Retain only hashes. Some(None) is a deletion, so it suppresses
            // the base; None alone permits the authenticated frozen lookup.
            let digest = match selected {
                None => None,
                Some(stored) => Some(stored.map(|v| posting_digest(&k[8..], &v)).transpose()?),
            };
            found.push(digest);
            Ok(())
        })?;
        if found.len() != probes.len() {
            return Err("temporal overlay result count differs".into());
        }
        let mut found = found.into_iter();
        for (k, c, scope) in batch {
            let actual = if scope == Scope::Fresh {
                None
            } else {
                match found.next().ok_or("temporal overlay missing selection")? {
                    Some(value) => value,
                    None if scope == Scope::Both => frozen(io, &c)?,
                    None => None,
                }
            };
            ready.push_back(checked(k, c, actual)?);
        }
        Ok(ready.pop_front())
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    #[derive(Default)]
    struct Memory {
        bodies: BTreeMap<u64, Vec<u8>>,
        next: u64,
        cache: pages::WriteCache,
    }
    impl PageIo for Memory {
        fn allocate(&mut self) -> Result<u64> {
            self.next += 1;
            Ok(self.next)
        }
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            self.bodies
                .get(&id)
                .cloned()
                .ok_or_else(|| "missing temporal fixture page".into())
        }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
            self.cache.invalidate(id);
            assert!(self.bodies.insert(id, raw).is_none());
            Ok(())
        }
        fn retire(&mut self, id: u64) -> Result<()> {
            self.cache.invalidate(id);
            assert!(self.bodies.remove(&id).is_some());
            Ok(())
        }
        fn page_format(&self) -> pages::PageFormat {
            pages::PageFormat::CompactV3
        }
        fn write_cache(&mut self) -> Option<&mut pages::WriteCache> {
            Some(&mut self.cache)
        }
    }
    const OWNER: &[u8] = b"ssynthetic-repeated-identity-with-long-suffix\0\0";
    fn snapshot(io: &Memory) -> Memory {
        Memory {
            bodies: io.bodies.clone(),
            next: io.next,
            cache: Default::default(),
        }
    }
    fn history(terms: u64) -> (Segments, Memory) {
        let mut s = Segments::new(7);
        let mut io = Memory::default();
        let mut input = (1..=terms)
            .filter(|t| matches!(t % 6, 0 | 1 | 5))
            .map(|term| {
                (
                    key(term, OWNER).unwrap(),
                    (term % 6 != 1).then(|| vec![2; 32]),
                )
            });
        s.apply_sorted(&mut io, 8, |_, _| Ok(input.next())).unwrap();
        (s, io)
    }
    fn edit(term: u64) -> (temporal::Change, Scope) {
        let expected = match term % 6 {
            0 | 5 => Some([2; 32]),
            2 => Some([9; 32]),
            _ => None,
        };
        let scope = match term % 6 {
            3 | 5 => Scope::Segments,
            4 => Scope::Fresh,
            _ => Scope::Both,
        };
        (
            temporal::Change {
                term,
                owner: OWNER.to_vec(),
                expected,
                new: (term % 6 != 0).then_some([4; 32]),
            },
            scope,
        )
    }
    fn prior(c: &temporal::Change) -> Result<Option<[u8; 32]>> {
        assert_eq!(
            c.term % 6,
            2,
            "tombstones, fresh identities and post-base IDs must suppress fallback"
        );
        Ok(Some([9; 32]))
    }
    fn comparison(terms: u64, pairs: usize) {
        use std::time::Instant;
        let (s, original) = history(terms);
        let mut reference = None;
        for pair in 0..pairs {
            for batch in [pair % 2 == 1, pair % 2 == 0] {
                let mut next = s.clone();
                let mut io = snapshot(&original);
                let mut inputs = (1..=terms).map(edit);
                let mut base_reads = 0;
                let mut frozen = |_: &mut Memory, c: &temporal::Change| {
                    base_reads += 1;
                    prior(c)
                };
                let start = Instant::now();
                if batch {
                    let mut exhausted = false;
                    apply_changes(
                        &mut io,
                        &mut next,
                        9,
                        |_| {
                            assert!(!exhausted);
                            let item = inputs.next();
                            exhausted = item.is_none();
                            Ok(item)
                        },
                        &mut frozen,
                    )
                    .unwrap();
                } else {
                    next.apply_sorted(&mut io, 9, |io, seen| {
                        let Some((c, scope)) = inputs.next() else {
                            return Ok(None);
                        };
                        let k = key(c.term, &c.owner)?;
                        let actual = if scope == Scope::Fresh {
                            None
                        } else {
                            match seen.selection(io, &k, 8)? {
                                Some(v) => v
                                    .map(|v| row(c.term, &c.owner, &v).map(|r| r.value))
                                    .transpose()?,
                                None if scope == Scope::Segments => None,
                                None => frozen(io, &c)?,
                            }
                        };
                        checked(k, c, actual).map(Some)
                    })
                    .unwrap();
                }
                let elapsed = start.elapsed();
                assert_eq!(base_reads, (terms + 4) / 6);
                next.check().unwrap();
                if pairs > 1 {
                    let counters = io.cache.metrics();
                    println!(
                        "{}",
                        json!({"terms":terms,"pair":pair,"batched":batch,
                        "elapsed_us":elapsed.as_micros(),"cache_hits":counters[0].1,
                        "page_decodes":counters[4].1,"frozen":base_reads})
                    );
                }
                let signature = (serde_json::to_vec(&next).unwrap(), io.next, io.bodies);
                if let Some(ref previous) = reference {
                    assert!(previous == &signature, "different temporal physical result");
                } else {
                    reference = Some(signature);
                }
            }
        }
    }
    #[test]
    fn temporal_batches_preserve_order_tombstones_base_fallback_and_physical_merges() {
        comparison(3331, 1);
    }

    #[test]
    fn temporal_batches_reject_late_conflicts_and_malformed_prior_digests() {
        let (s, io) = history(2200);
        for mode in 0..=4 {
            let mut next = s.clone();
            let mut staged = snapshot(&io);
            let mut inputs = (1..=2200).map(|term| {
                let (mut c, scope) = edit(term);
                if term == 2196 + mode {
                    c.expected = Some([99; 32]);
                }
                (c, scope)
            });
            let error = apply_changes(
                &mut staged,
                &mut next,
                9,
                |_| Ok(inputs.next()),
                |_, c| prior(c),
            )
            .unwrap_err();
            assert!(error.contains("preimage mismatch"));
            assert!(staged.next > io.next);
        }
        let (mut same, scope) = edit(5);
        same.new = same.expected;
        let mut input = [edit(4), (same, scope)].into_iter();
        let err = apply_changes(
            &mut snapshot(&io),
            &mut s.clone(),
            9,
            |_| Ok(input.next()),
            |_, _| panic!(),
        )
        .unwrap_err();
        assert!(err.contains("ineffective duplicate"));
        let mut s = Segments::new(7);
        let mut bad = Memory::default();
        let mut rows = [(key(5, OWNER).unwrap(), Some(vec![2; 33]))].into_iter();
        s.apply_sorted(&mut bad, 8, |_, _| Ok(rows.next())).unwrap();
        let mut edits = [edit(3), edit(5)].into_iter();
        let err =
            apply_changes(&mut bad, &mut s, 9, |_| Ok(edits.next()), |_, _| panic!()).unwrap_err();
        assert!(err.contains("shape differs"));
    }

    #[test]
    #[ignore = "release-mode synthetic historical-owner temporal differential"]
    fn temporal_batch_comparison() {
        for n in [96, 3250, 17920] {
            comparison(n, 5);
        }
    }
}
