//! Raw physical-page residency for ONE native callback's View.
//!
//! This does not authenticate a page or cache an authentication decision. Every
//! caller still checks its own expected digest, decoded summary and fences.
//! A fresh View starts empty (including predecessor versus staged successor).
//! Successful writes replace residency; retirement removes it; any IO failure
//! clears it. Nothing survives a callback, rollback, finalize or connection.
use crate::sql::Result;
use std::collections::{BTreeMap, VecDeque};

const MAX_BYTES: usize = 8 * 1024 * 1024;
const MAX_ENTRIES: usize = 512;
const ENTRY_OVERHEAD: usize = 128;

#[derive(Default)]
pub(super) struct Cache {
    values: BTreeMap<u64, Vec<u8>>,
    order: VecDeque<u64>,
    bytes: usize,
}
impl Cache {
    fn clear(&mut self) {
        self.values.clear();
        self.order.clear();
        self.bytes = 0;
    }
    fn remove(&mut self, id: u64) {
        if let Some(raw) = self.values.remove(&id) {
            self.bytes -= raw.len() + ENTRY_OVERHEAD;
            self.order.retain(|old| *old != id);
        }
    }
    fn insert(&mut self, id: u64, raw: &[u8]) {
        self.remove(id);
        let Some(charge) = raw.len().checked_add(ENTRY_OVERHEAD) else { return; };
        if charge > MAX_BYTES { return; }
        while self.bytes + charge > MAX_BYTES || self.values.len() >= MAX_ENTRIES {
            let Some(old) = self.order.pop_front() else {
                self.clear();
                break;
            };
            if let Some(value) = self.values.remove(&old) {
                self.bytes -= value.len() + ENTRY_OVERHEAD;
            }
        }
        self.values.insert(id, raw.to_vec());
        self.order.push_back(id);
        self.bytes += charge;
    }
    /// A one-use ordered read may reuse a staged or previously fetched
    /// body without inserting the coarse scan's misses into residency.
    pub(super) fn resident(&self, id: u64) -> Option<Vec<u8>> {
        self.values.get(&id).cloned()
    }
    pub(super) fn read(
        &mut self, id: u64, fetch: impl FnOnce() -> Result<Vec<u8>>,
    ) -> Result<(Vec<u8>, bool)> {
        if let Some(raw) = self.resident(id) { return Ok((raw, true)); }
        match fetch() {
            Ok(raw) => { self.insert(id, &raw); Ok((raw, false)) }
            Err(error) => { self.clear(); Err(error) }
        }
    }
    pub(super) fn write(
        &mut self, id: u64, raw: &[u8], persist: impl FnOnce() -> Result<()>,
    ) -> Result<()> {
        self.remove(id);
        match persist() {
            Ok(()) => { self.insert(id, raw); Ok(()) }
            Err(error) => { self.clear(); Err(error) }
        }
    }
    pub(super) fn retire(
        &mut self, id: u64, persist: impl FnOnce() -> Result<()>,
    ) -> Result<()> {
        self.remove(id);
        match persist() {
            Ok(()) => Ok(()),
            Err(error) => { self.clear(); Err(error) }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pages::{self, PageIo};
    #[derive(Default)]
    struct Memory {
        next: u64,
        bodies: BTreeMap<u64,Vec<u8>>,
        cache: Cache,
        fetches: u64,
    }
    impl PageIo for Memory {
        fn get(&mut self, id: u64) -> Result<Vec<u8>> {
            let bodies = &self.bodies;
            let fetches = &mut self.fetches;
            self.cache.read(id, || {
                *fetches += 1;
                bodies.get(&id).cloned().ok_or_else(|| "missing test page".into())
            }).map(|(raw,_)| raw)
        }
        fn allocate(&mut self) -> Result<u64> { self.next += 1; Ok(self.next) }
        fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
            let bodies = &mut self.bodies;
            self.cache.write(id, &raw, || { bodies.insert(id,raw.clone()); Ok(()) })
        }
        fn retire(&mut self, id: u64) -> Result<()> {
            let bodies = &mut self.bodies;
            self.cache.retire(id, || { bodies.remove(&id); Ok(()) })
        }
    }
    #[test]
    fn callback_page_cache_keeps_real_page_digest_fence_and_successor_checks() {
        let mut io = Memory::default();
        let root = pages::edit(&mut io, None, &[pages::Change {
            key:b"a".to_vec(), expected:None, new:Some(b"old".to_vec()),
        }]).unwrap().unwrap();
        io.cache.clear();
        assert_eq!(pages::get(&mut io,Some(&root),b"a").unwrap(),Some(b"old".to_vec()));
        let fetched = io.fetches;
        let mut wrong = root.clone();
        wrong.digest[0] ^= 1;
        assert!(pages::get(&mut io,Some(&wrong),b"a").is_err());
        wrong = root.clone();
        wrong.last = b"b".to_vec();
        assert!(pages::get(&mut io,Some(&wrong),b"a").is_err());
        assert_eq!(io.fetches,fetched, "both rejected warm cached bytes");
        let next = pages::edit(&mut io,Some(&root),&[pages::Change {
            key:b"a".to_vec(), expected:Some(b"old".to_vec()), new:Some(b"new".to_vec()),
        }]).unwrap().unwrap();
        assert_eq!(pages::get(&mut io,Some(&next),b"a").unwrap(),Some(b"new".to_vec()));
        assert!(pages::get(&mut io,Some(&root),b"a").is_err());
        assert!(pages::edit(&mut io,Some(&next),&[pages::Change {
            key:b"a".to_vec(), expected:Some(b"new".to_vec()), new:None,
        }]).unwrap().is_none());
        assert!(pages::get(&mut io,Some(&next),b"a").is_err());
    }
    #[test]
    fn callback_page_cache_reuses_bytes_but_not_authority_or_views() {
        let mut cache = Cache::default();
        assert_eq!(cache.read(7, || Ok(b"first".to_vec())).unwrap(), (b"first".to_vec(), false));
        assert_eq!(cache.read(7, || panic!("must reuse callback bytes")).unwrap(), (b"first".to_vec(), true));
        // Raw residency does not claim that bytes match a caller's expectation.
        let raw = cache.read(7, || unreachable!()).unwrap().0;
        assert_ne!(crate::model::digest(&raw), crate::model::digest(b"different"));
        let mut next = Cache::default();
        assert_eq!(next.read(7, || Ok(b"successor".to_vec())).unwrap(), (b"successor".to_vec(), false));
    }
    #[test]
    fn callback_page_cache_write_retire_and_failed_io_preserve_visibility() {
        let mut cache = Cache::default();
        cache.read(1, || Ok(b"old".to_vec())).unwrap();
        cache.write(1, b"new", || Ok(())).unwrap();
        assert_eq!(cache.resident(1).as_deref(), Some(b"new".as_slice()));
        assert_eq!(cache.read(1, || unreachable!()).unwrap().0, b"new".to_vec());
        cache.retire(1, || Ok(())).unwrap();
        assert!(cache.resident(1).is_none());
        assert!(cache.read(1, || Err("retired".into())).is_err());
        cache.write(2, b"other", || Ok(())).unwrap();
        assert!(cache.write(1, b"unpublished", || Err("write failed".into())).is_err());
        assert!(cache.values.is_empty());
        assert_eq!(cache.read(1, || Ok(b"rolled back".to_vec())).unwrap(), (b"rolled back".to_vec(), false));
        assert!(cache.retire(1, || Err("retire failed".into())).is_err());
        assert!(cache.values.is_empty());
    }
    #[test]
    fn callback_page_cache_is_byte_and_entry_bounded_with_replacement() {
        let mut cache = Cache::default();
        for id in 0..MAX_ENTRIES * 3 {
            cache.write(id as u64, &[5; 32], || Ok(())).unwrap();
            assert!(cache.values.len() <= MAX_ENTRIES);
            assert!(cache.bytes <= MAX_BYTES);
            assert_eq!(cache.values.len(), cache.order.len());
        }
        assert!(!cache.values.contains_key(&0));
        cache.write(9, &[7; 64], || Ok(())).unwrap();
        cache.write(9, &[8; 128], || Ok(())).unwrap();
        assert_eq!(cache.order.iter().filter(|id| **id == 9).count(), 1);
        for id in 10_000..10_032 {
            cache.write(id, &vec![0; 1024 * 1024], || Ok(())).unwrap();
            assert!(cache.bytes <= MAX_BYTES);
        }
        cache.write(99_999, &vec![0; MAX_BYTES], || Ok(())).unwrap();
        assert!(!cache.values.contains_key(&99_999));
        assert_eq!(cache.bytes, cache.values.values().map(|raw| raw.len()+ENTRY_OVERHEAD).sum::<usize>());
    }
}
