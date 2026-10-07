//! Versioned compact temporal page codec. IDs are meaningful only under the
//! authenticated dictionaries of the enclosing manifest; allocation order is
//! never canonical owner-key order. Legacy RHXTMV01 bytes are rejected.
use serde::{Deserialize, Serialize};
use std::cmp::Ordering;
type Result<T> = std::result::Result<T, String>;
pub(crate) const PROFILE: &str = "rhx-temporal-compact-v2";
pub(crate) const MAGIC: &[u8; 8] = b"RHXTMV02";
pub const OPEN_END: u64 = u64::MAX;
pub(crate) const HEADER: usize = 72;
pub(crate) const LEAF_SLOT: usize = 40;
pub(crate) const BRANCH_SLOT: usize = 58;
pub(crate) const PAGE_BYTES: usize = 16 * 1024;
pub(crate) const MAX_OWNER_BYTES: usize = 64 * 1024;
pub(crate) const MAX_HEIGHT: u8 = 32;
fn fail(s: &str) -> String {
    format!("rhx temporal: {s}")
}

pub(crate) fn guard() -> Result<u64> {
    let config = Config::default();
    let row = Leaf {
        key: Key {
            term: 1,
            owner: OwnerId(2),
        },
        born: 0,
        end: OPEN_END,
        value: ValueId(2),
    };
    let node = Node {
        id: 1,
        height: 0,
        lo: Bound::Minus,
        hi: Bound::Plus,
        born: 0,
        end: OPEN_END,
        body: Body::Leaf(vec![row.clone()]),
    };
    let raw = encode(&node, &config)?;
    if raw.len() != HEADER + LEAF_SLOT || decode(1, &raw, &config)? != node {
        return Err(fail("compact guard codec width/roundtrip differs"));
    }
    let mut old = raw.clone();
    old[..8].copy_from_slice(b"RHXTMV01");
    if decode(1, &old, &config).is_ok() {
        return Err(fail("compact guard accepted legacy format"));
    }
    let mut owner = |id: OwnerId| -> Result<Vec<u8>> {
        match id.0 {
            2 => Ok(b"a".to_vec()),
            1 => Ok(b"z".to_vec()),
            _ => Err(fail("unknown guard owner")),
        }
    };
    let mut term = |id: u64| -> Result<()> {
        if id == 1 {
            Ok(())
        } else {
            Err(fail("unknown guard term"))
        }
    };
    let mut value = |t: u64, v: ValueId| -> Result<()> {
        if t == 1 && v.0 == 2 {
            Ok(())
        } else {
            Err(fail("unknown guard value"))
        }
    };
    validate_node(&node, &config, &mut owner, &mut term, &mut value)?;
    // Owner ID order is deliberately the opposite of canonical-byte order.
    let mut ordered = node.clone();
    if let Body::Leaf(rows) = &mut ordered.body {
        let mut next = row.clone();
        next.key.owner = OwnerId(1);
        rows.push(next);
    }
    validate_node(&ordered, &config, &mut owner, &mut term, &mut value)?;
    if let Body::Leaf(rows) = &mut ordered.body {
        rows.reverse();
    }
    if validate_node(&ordered, &config, &mut owner, &mut term, &mut value).is_ok() {
        return Err(fail("compact guard used numeric owner order"));
    }
    let mut unknown = node.clone();
    unknown.lo = Bound::Key(Key {
        term: 99,
        owner: OwnerId(2),
    });
    if validate_node(&unknown, &config, &mut owner, &mut term, &mut value).is_ok() {
        return Err(fail("compact guard accepted unknown bound term"));
    }
    let mut wrong = node.clone();
    if let Body::Leaf(rows) = &mut wrong.body {
        rows[0].value = ValueId(0);
    }
    if validate_node(&wrong, &config, &mut owner, &mut term, &mut value).is_ok() {
        return Err(fail("compact guard accepted invalid value"));
    }
    let bad = Config {
        leaf_q: u16::MAX,
        branch_q: 48,
    };
    if encode(&node, &bad).is_ok() || decode(1, &raw, &bad).is_ok() {
        return Err(fail("compact guard accepted invalid capacity"));
    }
    Ok(8)
}
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
pub struct OwnerId(pub u64);
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
pub struct ValueId(pub u64);
impl ValueId {
    pub const PRESENCE: Self = Self(1);
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub leaf_q: u16,
    pub branch_q: u16,
}
impl Default for Config {
    fn default() -> Self {
        Self {
            leaf_q: 64,
            branch_q: 48,
        }
    }
}
impl Config {
    pub(crate) fn q(&self, height: u8) -> usize {
        if height == 0 {
            self.leaf_q as usize
        } else {
            self.branch_q as usize
        }
    }
    pub(crate) fn check(&self) -> Result<()> {
        for (q, slot) in [
            (self.leaf_q as usize, LEAF_SLOT),
            (self.branch_q as usize, BRANCH_SLOT),
        ] {
            if q < 2 || HEADER + 5 * q * slot > PAGE_BYTES {
                return Err(fail("invalid fixed-slot capacity"));
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Key {
    pub term: u64,
    pub owner: OwnerId,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) enum Bound {
    Minus,
    Key(Key),
    Plus,
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Leaf {
    pub key: Key,
    pub born: u64,
    pub end: u64,
    pub value: ValueId,
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Router {
    pub lo: Bound,
    pub hi: Bound,
    pub born: u64,
    pub end: u64,
    pub child: u64,
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) enum Body {
    Leaf(Vec<Leaf>),
    Branch(Vec<Router>),
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Node {
    pub id: u64,
    pub height: u8,
    pub lo: Bound,
    pub hi: Bound,
    pub born: u64,
    pub end: u64,
    pub body: Body,
}
impl Node {
    pub(crate) fn len(&self) -> usize {
        match &self.body {
            Body::Leaf(v) => v.len(),
            Body::Branch(v) => v.len(),
        }
    }
    pub(crate) fn live(&self, cut: u64) -> usize {
        match &self.body {
            Body::Leaf(v) => v.iter().filter(|r| r.born <= cut && cut < r.end).count(),
            Body::Branch(v) => v.iter().filter(|r| r.born <= cut && cut < r.end).count(),
        }
    }
}

pub(crate) fn put64(out: &mut Vec<u8>, n: u64) {
    out.extend_from_slice(&n.to_le_bytes());
}
pub(crate) fn put_key(out: &mut Vec<u8>, key: Key) {
    put64(out, key.term);
    put64(out, key.owner.0);
}
pub(crate) fn put_bound(out: &mut Vec<u8>, b: Bound) {
    match b {
        Bound::Minus => {
            out.push(0);
            out.extend_from_slice(&[0; 16]);
        }
        Bound::Key(k) => {
            out.push(1);
            put_key(out, k);
        }
        Bound::Plus => {
            out.push(2);
            out.extend_from_slice(&[0; 16]);
        }
    }
}
pub(crate) fn encode(n: &Node, config: &Config) -> Result<Vec<u8>> {
    config.check()?;
    if n.id == 0
        || n.height > MAX_HEIGHT
        || n.born >= n.end
        || matches!(
            (&n.body, n.height),
            (Body::Leaf(_), 1..) | (Body::Branch(_), 0)
        )
    {
        return Err(fail("invalid page shape"));
    }
    if n.len() > 5 * config.q(n.height) {
        return Err(fail("unrepaired node cannot be serialized"));
    }
    let mut out = Vec::with_capacity(PAGE_BYTES);
    out.extend_from_slice(MAGIC);
    put64(&mut out, n.id);
    out.push(2);
    out.push(n.height);
    put_bound(&mut out, n.lo);
    put_bound(&mut out, n.hi);
    put64(&mut out, n.born);
    put64(&mut out, n.end);
    out.extend_from_slice(&(n.len() as u32).to_le_bytes());
    match &n.body {
        Body::Leaf(rows) => {
            for r in rows {
                put_key(&mut out, r.key);
                put64(&mut out, r.born);
                put64(&mut out, r.end);
                put64(&mut out, r.value.0);
            }
        }
        Body::Branch(rows) => {
            for r in rows {
                put_bound(&mut out, r.lo);
                put_bound(&mut out, r.hi);
                put64(&mut out, r.born);
                put64(&mut out, r.end);
                put64(&mut out, r.child);
            }
        }
    }
    if out.len() > PAGE_BYTES {
        return Err(fail("fixed-slot page overflow"));
    }
    Ok(out)
}
pub(crate) struct Decoder<'a> {
    pub raw: &'a [u8],
    pub at: usize,
}
impl<'a> Decoder<'a> {
    pub fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let end = self
            .at
            .checked_add(n)
            .ok_or_else(|| fail("length overflow"))?;
        let out = self
            .raw
            .get(self.at..end)
            .ok_or_else(|| fail("truncated page"))?;
        self.at = end;
        Ok(out)
    }
    pub fn byte(&mut self) -> Result<u8> {
        Ok(self.take(1)?[0])
    }
    pub fn u64(&mut self) -> Result<u64> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().unwrap()))
    }
    pub fn key(&mut self) -> Result<Key> {
        Ok(Key {
            term: self.u64()?,
            owner: OwnerId(self.u64()?),
        })
    }
    pub fn bound(&mut self) -> Result<Bound> {
        let tag = self.byte()?;
        let k = self.key()?;
        match tag {
            1 => Ok(Bound::Key(k)),
            0 | 2 if k.term == 0 && k.owner.0 == 0 => {
                Ok(if tag == 0 { Bound::Minus } else { Bound::Plus })
            }
            _ => Err(fail("noncanonical bound")),
        }
    }
}
pub(crate) fn decode(id: u64, raw: &[u8], config: &Config) -> Result<Node> {
    config.check()?;
    if raw.len() < HEADER || raw.len() > PAGE_BYTES {
        return Err(fail("page byte envelope"));
    }
    let mut d = Decoder { raw, at: 0 };
    if d.take(8)? != MAGIC || d.u64()? != id || id == 0 || d.byte()? != 2 {
        return Err(fail("page domain/ID mismatch"));
    }
    let height = d.byte()?;
    if height > MAX_HEIGHT {
        return Err(fail("height envelope"));
    }
    let lo = d.bound()?;
    let hi = d.bound()?;
    let born = d.u64()?;
    let end = d.u64()?;
    let count = u32::from_le_bytes(d.take(4)?.try_into().unwrap()) as usize;
    let slot = if height == 0 { LEAF_SLOT } else { BRANCH_SLOT };
    if count > 5 * config.q(height) || raw.len() != HEADER + count * slot || born >= end {
        return Err(fail("page capacity/lifetime mismatch"));
    }
    let body = if height == 0 {
        let mut rows = Vec::with_capacity(count);
        for _ in 0..count {
            rows.push(Leaf {
                key: d.key()?,
                born: d.u64()?,
                end: d.u64()?,
                value: ValueId(d.u64()?),
            });
        }
        Body::Leaf(rows)
    } else {
        let mut rows = Vec::with_capacity(count);
        for _ in 0..count {
            rows.push(Router {
                lo: d.bound()?,
                hi: d.bound()?,
                born: d.u64()?,
                end: d.u64()?,
                child: d.u64()?,
            });
        }
        Body::Branch(rows)
    };
    Ok(Node {
        id,
        height,
        lo,
        hi,
        born,
        end,
        body,
    })
}

pub(crate) fn validate_node(
    node: &Node,
    config: &Config,
    resolve_owner: &mut impl FnMut(OwnerId) -> Result<Vec<u8>>,
    validate_term: &mut impl FnMut(u64) -> Result<()>,
    validate_value: &mut impl FnMut(u64, ValueId) -> Result<()>,
) -> Result<()> {
    config.check()?;
    if node.id == 0
        || node.height > MAX_HEIGHT
        || node.born >= node.end
        || node.len() > 5 * config.q(node.height)
        || matches!(
            (&node.body, node.height),
            (Body::Leaf(_), 1..) | (Body::Branch(_), 0)
        )
    {
        return Err(fail("invalid page shape/capacity"));
    }
    fn key(
        key: Key,
        resolve: &mut impl FnMut(OwnerId) -> Result<Vec<u8>>,
    ) -> Result<(u64, Vec<u8>)> {
        if key.term == 0 || key.owner.0 == 0 {
            return Err(fail("invalid compact key"));
        }
        let raw = resolve(key.owner)?;
        if raw.len() > MAX_OWNER_BYTES {
            return Err(fail("owner key exceeds envelope"));
        }
        Ok((key.term, raw))
    }
    fn bound(
        a: Bound,
        b: Bound,
        resolve: &mut impl FnMut(OwnerId) -> Result<Vec<u8>>,
    ) -> Result<Ordering> {
        // Resolve even equal IDs: equality is not authority for an unknown ID.
        let a = match a {
            Bound::Key(k) => Some(key(k, resolve)?),
            _ => None,
        };
        let b = match b {
            Bound::Key(k) => Some(key(k, resolve)?),
            _ => None,
        };
        Ok(match (a, b) {
            (Some(a), Some(b)) => a.cmp(&b),
            _ => unreachable!("sentinels handled by outer comparator"),
        })
    }
    let mut cmp = |a: Bound, b: Bound| -> Result<Ordering> {
        for b in [a, b] {
            if let Bound::Key(k) = b {
                validate_term(k.term)?;
            }
        }
        match (a, b) {
            (Bound::Key(_), Bound::Key(_)) => bound(a, b, resolve_owner),
            (Bound::Key(k), _) => {
                key(k, resolve_owner)?;
                Ok(if b == Bound::Plus {
                    Ordering::Less
                } else {
                    Ordering::Greater
                })
            }
            (_, Bound::Key(k)) => {
                key(k, resolve_owner)?;
                Ok(if a == Bound::Minus {
                    Ordering::Less
                } else {
                    Ordering::Greater
                })
            }
            (Bound::Minus, Bound::Minus) | (Bound::Plus, Bound::Plus) => Ok(Ordering::Equal),
            (Bound::Minus, Bound::Plus) => Ok(Ordering::Less),
            (Bound::Plus, Bound::Minus) => Ok(Ordering::Greater),
        }
    };
    if cmp(node.lo, node.hi)? != Ordering::Less {
        return Err(fail("invalid page rectangle"));
    }
    match &node.body {
        Body::Leaf(rows) => {
            let mut previous: Option<&Leaf> = None;
            for r in rows {
                if r.born < node.born
                    || r.born >= r.end
                    || r.end > node.end
                    || cmp(node.lo, Bound::Key(r.key))? == Ordering::Greater
                    || cmp(Bound::Key(r.key), node.hi)? != Ordering::Less
                    || r.value.0 == 0
                {
                    return Err(fail("leaf entry outside rectangle"));
                }
                validate_value(r.key.term, r.value)?;
                if let Some(p) = previous {
                    let c = cmp(Bound::Key(p.key), Bound::Key(r.key))?;
                    if c == Ordering::Greater
                        || (c == Ordering::Equal && (p.born >= r.born || p.end > r.born))
                    {
                        return Err(fail("leaf versions overlap or are unordered"));
                    }
                }
                previous = Some(r);
            }
        }
        Body::Branch(rows) => {
            let mut previous: Option<&Router> = None;
            for r in rows {
                if r.child == 0
                    || r.child == node.id
                    || r.born < node.born
                    || r.born >= r.end
                    || r.end > node.end
                    || cmp(r.lo, r.hi)? != Ordering::Less
                    || cmp(node.lo, r.lo)? == Ordering::Greater
                    || cmp(r.hi, node.hi)? == Ordering::Greater
                {
                    return Err(fail("router outside rectangle"));
                }
                if let Some(p) = previous {
                    let c = cmp(p.lo, r.lo)?;
                    if c == Ordering::Greater || (c == Ordering::Equal && p.born >= r.born) {
                        return Err(fail("routers unordered"));
                    }
                }
                previous = Some(r);
            }
        }
    }
    Ok(())
}
