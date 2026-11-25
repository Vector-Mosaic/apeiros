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
fn row(term: u64, owner: &[u8], v: &[u8]) -> Result<temporal::Row> {
    if v.len() != 32 || owner.is_empty() || owner.len() > MAX_OWNER_BYTES {
        return Err("temporal posting row shape differs".into());
    }
    Ok(temporal::Row {
        term,
        owner: owner.to_vec(),
        value: v.try_into().unwrap(),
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
    history.changes.apply_sorted(&mut io, cut, |io, seen| {
        let Some(c) = cursor.next()? else {
            return Ok(None);
        };
        let k = key(c.term, &c.owner)?;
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
        let actual = if c.term >= prior_next_term || owner_id.0 >= prior_next_owner {
            // Each predecessor posting needed both of its dictionary IDs.
            // An ID allocated by this very plan proves predecessor absence
            // across both the mutable segments and the sealed base.
            io.view.count("temporal_predecessor_absent_new_identity", 1);
            None
        } else {
            match seen.selection(io, &k, previous)? {
                Some(stored) => stored
                    .map(|v| row(c.term, &c.owner, &v).map(|r| r.value))
                    .transpose()?,
                None if c.term >= history.base_next_term || owner_id.0 >= history.base_next_owner => {
                    None
                }
                None => temporal::get_at(io, tree, base_cut, c.term, &c.owner)?
                    .0
                    .map(|r| r.value),
            }
        };
        if actual != c.expected || c.expected == c.new {
            return Err("temporal posting preimage mismatch or ineffective duplicate".into());
        }
        Ok(Some((k, c.new.map(|v| v.to_vec()))))
    })?;
    state.tree.latest_cut = cut;
    Ok(())
}
