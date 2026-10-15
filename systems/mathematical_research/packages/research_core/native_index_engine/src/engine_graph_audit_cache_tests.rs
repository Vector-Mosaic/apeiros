//! Pure native helper tests. Connection/snapshot admission and cold SQLite
//! reopen are exercised by the loaded-extension tests, not this memory IO.
use super::*;
use crate::compact_dictionary::CompactState;
use crate::temporal_codec::{Key, Leaf, ValueId};
use sha2::{Digest, Sha256};

#[derive(Clone, Default)]
struct Memory {
    next: u64,
    bodies: BTreeMap<u64, Vec<u8>>,
    reads: BTreeMap<u64, usize>,
}

impl PageIo for Memory {
    fn get(&mut self, id: u64) -> Result<Vec<u8>> {
        *self.reads.entry(id).or_default() += 1;
        self.bodies
            .get(&id)
            .cloned()
            .ok_or_else(|| "missing fixture page".into())
    }

    fn allocate(&mut self) -> Result<u64> {
        self.next += 1;
        Ok(self.next)
    }

    fn put(&mut self, id: u64, raw: Vec<u8>) -> Result<()> {
        self.bodies.insert(id, raw);
        Ok(())
    }

    fn retire(&mut self, id: u64) -> Result<()> {
        self.bodies.remove(&id);
        Ok(())
    }
}

fn map(io: &mut Memory, rows: Vec<(Vec<u8>, Vec<u8>)>) -> Option<pages::Root> {
    let mut changes: Vec<_> = rows
        .into_iter()
        .map(|(key, raw)| pages::Change {
            key,
            expected: None,
            new: Some(raw),
        })
        .collect();
    changes.sort_unstable_by(|a, b| a.key.cmp(&b.key));
    pages::edit(io, None, &changes).unwrap()
}

fn body_digest(id: u64, raw: &[u8]) -> Vec<u8> {
    let mut digest = Sha256::new();
    digest.update(b"rhx.temporal-stable-page-directory.v1\0");
    digest.update(id.to_be_bytes());
    digest.update(raw);
    digest.finalize().to_vec()
}

struct Fixture {
    io: Memory,
    manifest: Manifest,
    node: Node,
    middle_owner: Vec<u8>,
    target_hash: [u8; 32],
}

impl Fixture {
    fn new(records: usize) -> Self {
        assert!((1..=320).contains(&records));
        let mut io = Memory::default();
        let mut compact = CompactState::default();
        let owner_raws: Vec<_> = ["a", "m", "z"]
            .into_iter()
            .map(|name| model::encode_key(&[json!(name)]).unwrap())
            .collect();
        let owner_rows: Vec<_> = owner_raws
            .iter()
            .map(|raw| (raw.as_slice(), crate::temporal::owner_key_digest(raw)))
            .collect();
        compact.owners.admit(&mut io, &owner_rows).unwrap();
        let owner_keys = map(
            &mut io,
            owner_rows
                .iter()
                .map(|(raw, digest)| (digest.to_vec(), raw.to_vec()))
                .collect(),
        );
        let head = model::encode_key(&[
            json!("head"),
            json!("project"),
            json!("kind"),
            json!(""),
            json!(""),
        ])
        .unwrap();
        let lexical = model::encode_key(&[
            json!("lexical"),
            json!("project"),
            json!("kind"),
            json!(""),
            json!(""),
            json!("content"),
            json!("x"),
        ])
        .unwrap();
        let terms = map(
            &mut io,
            vec![
                (head.clone(), 1u64.to_be_bytes().to_vec()),
                (lexical.clone(), 2u64.to_be_bytes().to_vec()),
            ],
        );
        compact.terms_by_id = map(
            &mut io,
            vec![
                (1u64.to_be_bytes().to_vec(), head),
                (2u64.to_be_bytes().to_vec(), lexical),
            ],
        );
        let target = model::encode_key(&[
            json!("project"),
            json!("kind"),
            json!(""),
            json!(""),
            json!("m"),
            json!(1),
        ])
        .unwrap();
        let target_hash: [u8; 32] = Sha256::digest(&target).into();
        compact
            .targets
            .admit(&mut io, &[(target.as_slice(), target_hash)])
            .unwrap();
        let targets = map(&mut io, vec![(target_hash.to_vec(), target)]);
        let id = io.allocate().unwrap();
        // Repeated canonical key, disjoint lifetimes: enough physical rows and
        // all-cut epochs to cross multiple transport boundaries.
        let node = Node {
            id,
            height: 0,
            lo: Bound::Key(Key {
                term: 2,
                owner: OwnerId(1),
            }),
            hi: Bound::Key(Key {
                term: 2,
                owner: OwnerId(3),
            }),
            born: 0,
            end: tc::OPEN_END,
            body: Body::Leaf(
                (0..records)
                    .map(|n| Leaf {
                        key: Key {
                            term: 2,
                            owner: OwnerId(2),
                        },
                        born: (2 * n) as u64,
                        end: (2 * n + 1) as u64,
                        value: ValueId::PRESENCE,
                    })
                    .collect(),
            ),
        };
        let roots_at_cut = map(
            &mut io,
            vec![(0u64.to_be_bytes().to_vec(), id.to_be_bytes().to_vec())],
        );
        let mut manifest = Manifest::empty("a".repeat(64));
        manifest.temporal = Some(
            TemporalState::from_bulk(
                "project".into(),
                crate::temporal::Tree {
                    config: tc::Config::default(),
                    latest_cut: (2 * records) as u64,
                    current_root: id,
                    directory: None,
                    roots_at_cut,
                },
                terms,
                owner_keys,
                targets,
                3,
                compact,
            )
            .unwrap(),
        );
        let mut fixture = Self {
            io,
            manifest,
            node,
            middle_owner: owner_raws[1].clone(),
            target_hash,
        };
        fixture.authenticate_node();
        fixture.io.reads.clear();
        fixture
    }

    fn authenticate_node(&mut self) {
        let t = self.manifest.temporal.as_mut().unwrap();
        let raw = tc::encode(&self.node, &t.tree.config).unwrap();
        let key = self.node.id.to_be_bytes().to_vec();
        let prior = pages::get(&mut self.io, t.tree.directory.as_ref(), &key).unwrap();
        self.io.put(self.node.id, raw.clone()).unwrap();
        t.tree.directory = pages::edit(
            &mut self.io,
            t.tree.directory.as_ref(),
            &[pages::Change {
                key,
                expected: prior,
                new: Some(body_digest(self.node.id, &raw)),
            }],
        )
        .unwrap();
        self.manifest.next_page = self.io.next + 1;
    }

    fn expected_rows(&self) -> Vec<Value> {
        let Body::Leaf(rows) = &self.node.body else {
            panic!("leaf fixture required")
        };
        let mut result: Vec<_> = rows
            .iter()
            .map(|r| {
                json!({
                    "type":"leaf", "term":2, "owner_id":2,
                    "owner_key_hex":hex(&self.middle_owner), "born":r.born, "end":r.end,
                    "value_id":1, "value_digest":hex(&[1; 32]),
                })
            })
            .collect();
        let latest = self.manifest.temporal.as_ref().unwrap().tree.latest_cut;
        for cut in 0..(2 * rows.len()) as u64 {
            result.push(json!({"type":"epoch", "born":cut,
                "end":if cut + 1 == 2 * rows.len() as u64 { latest + 1 } else { cut + 1 },
                "live":if cut % 2 == 0 { 1 } else { 0 }, "branch_partition":false}));
        }
        result
    }
}

fn request(id: u64, cursor: usize, limit: usize, byte_limit: usize) -> Request {
    let request: Request = serde_json::from_value(json!({
        "op":"audit_graph_node", "kind":"temporal_page", "id":id,
        "cursor":cursor, "limit":limit, "byte_limit":byte_limit,
    }))
    .unwrap();
    request.check().unwrap();
    request
}

#[test]
fn prepared_pagination_matches_cold_authentication_and_exact_physical_rows() {
    let mut fixture = Fixture::new(150);
    let expected = fixture.expected_rows();
    let mut dictionaries = DictionaryCache::default();
    let prepared = prepare_temporal(
        &mut fixture.io,
        &fixture.manifest,
        fixture.node.id,
        &mut dictionaries,
    )
    .unwrap();
    assert_eq!(prepared.node.len(), 150);
    assert_eq!(prepared.intervals.len(), 300);
    let loads_after_prepare: usize = fixture.io.reads.values().sum();
    let mut all_rows = Vec::new();
    let mut cursor = 0;
    loop {
        let req = request(fixture.node.id, cursor, 128, 1024 * 1024);
        let warm = temporal_response(
            &mut fixture.io,
            &fixture.manifest,
            &req,
            &prepared,
            &mut dictionaries,
        )
        .unwrap();
        let mut cold_io = fixture.io.clone();
        let mut cold_dictionaries = DictionaryCache::default();
        let cold_prepared = prepare_temporal(
            &mut cold_io,
            &fixture.manifest,
            fixture.node.id,
            &mut cold_dictionaries,
        )
        .unwrap();
        let cold = temporal_response(
            &mut cold_io,
            &fixture.manifest,
            &req,
            &cold_prepared,
            &mut cold_dictionaries,
        )
        .unwrap();
        assert_eq!(warm, cold);
        assert_eq!(warm["cursor"], json!(cursor));
        assert_eq!(warm["total_rows"], json!(expected.len()));
        assert_eq!(warm["refs"], json!([]));
        assert_eq!(warm["complete_graph"], false);
        assert_eq!(warm["source_relation"], false);
        let rows = warm["rows"].as_array().unwrap();
        assert!(!rows.is_empty());
        assert!(rows.len() <= 128);
        assert_eq!(rows.as_slice(), &expected[cursor..cursor + rows.len()]);
        all_rows.extend(rows.iter().cloned());
        if warm["done"] == true {
            assert!(warm["next_cursor"].is_null());
            break;
        }
        cursor += rows.len();
        assert_eq!(warm["next_cursor"], json!(cursor));
    }
    assert_eq!(all_rows, expected);
    assert_eq!(fixture.io.reads.get(&fixture.node.id), Some(&1));
    assert_eq!(
        fixture.io.reads.values().sum::<usize>(),
        loads_after_prepare
    );
    assert_eq!(dictionaries.owner_misses, 3);
    assert!(dictionaries.owner_hits > 150);
}

#[test]
fn smaller_batches_and_exact_eof_preserve_body_to_epoch_boundary() {
    let mut fixture = Fixture::new(3);
    let expected = fixture.expected_rows();
    let mut dictionaries = DictionaryCache::default();
    let prepared = prepare_temporal(
        &mut fixture.io,
        &fixture.manifest,
        fixture.node.id,
        &mut dictionaries,
    )
    .unwrap();
    for (cursor, expected_row) in expected.iter().enumerate() {
        let req = request(fixture.node.id, cursor, 1, 1024);
        let result = temporal_response(
            &mut fixture.io,
            &fixture.manifest,
            &req,
            &prepared,
            &mut dictionaries,
        )
        .unwrap();
        assert_eq!(result["rows"], json!([expected_row]));
        assert_eq!(result["done"], cursor + 1 == expected.len());
    }
    let req = request(fixture.node.id, expected.len(), 128, 1024);
    let eof = temporal_response(
        &mut fixture.io,
        &fixture.manifest,
        &req,
        &prepared,
        &mut dictionaries,
    )
    .unwrap();
    assert_eq!(eof["rows"], json!([]));
    assert_eq!(eof["done"], true);
    assert!(eof["next_cursor"].is_null());
}

#[test]
fn invalid_cursor_or_untransportable_row_does_not_consume_prepared_proof() {
    let mut fixture = Fixture::new(3);
    let mut dictionaries = DictionaryCache::default();
    let prepared = prepare_temporal(
        &mut fixture.io,
        &fixture.manifest,
        fixture.node.id,
        &mut dictionaries,
    )
    .unwrap();
    let req = request(fixture.node.id, 10, 128, 1024);
    assert!(
        temporal_response(
            &mut fixture.io,
            &fixture.manifest,
            &req,
            &prepared,
            &mut dictionaries
        )
        .is_err()
    );
    // Deliberately below the public transport minimum to exercise the indivisible
    // row guard directly; public request admission is tested separately.
    let mut tiny = request(fixture.node.id, 0, 128, 1024);
    tiny.byte_limit = 1;
    assert!(
        temporal_response(
            &mut fixture.io,
            &fixture.manifest,
            &tiny,
            &prepared,
            &mut dictionaries
        )
        .is_err()
    );
    let valid = request(fixture.node.id, 0, 128, 1024 * 1024);
    let result = temporal_response(
        &mut fixture.io,
        &fixture.manifest,
        &valid,
        &prepared,
        &mut dictionaries,
    )
    .unwrap();
    assert_eq!(result["rows"], json!(fixture.expected_rows()));
    assert_eq!(fixture.io.reads.get(&fixture.node.id), Some(&1));
}

#[test]
fn cold_preparation_rejects_body_and_directory_tampering() {
    for tamper_body in [true, false] {
        let mut fixture = Fixture::new(3);
        if tamper_body {
            let raw = fixture.io.bodies.get_mut(&fixture.node.id).unwrap();
            *raw.last_mut().unwrap() ^= 1;
        } else {
            fixture
                .manifest
                .temporal
                .as_mut()
                .unwrap()
                .tree
                .directory
                .as_mut()
                .unwrap()
                .digest[0] ^= 1;
        }
        assert!(
            prepare_temporal(
                &mut fixture.io,
                &fixture.manifest,
                fixture.node.id,
                &mut DictionaryCache::default()
            )
            .is_err()
        );
    }
}

#[test]
fn full_preparation_rejects_authenticated_bad_rows_after_first_transport_batch() {
    let mut fixture = Fixture::new(150);
    let Body::Leaf(rows) = &mut fixture.node.body else {
        unreachable!()
    };
    rows[149].value = ValueId(2); // A target ID cannot substitute for lexical presence.
    fixture.authenticate_node();
    assert!(
        prepare_temporal(
            &mut fixture.io,
            &fixture.manifest,
            fixture.node.id,
            &mut DictionaryCache::default()
        )
        .is_err()
    );
}

#[test]
fn full_preparation_still_rejects_unpublished_lifetimes() {
    let mut fixture = Fixture::new(150);
    fixture.manifest.temporal.as_mut().unwrap().tree.latest_cut = 1;
    assert!(
        prepare_temporal(
            &mut fixture.io,
            &fixture.manifest,
            fixture.node.id,
            &mut DictionaryCache::default()
        )
        .is_err()
    );
}

#[test]
fn prepared_branch_pages_preserve_partitions_and_child_allocator_checks() {
    let mut fixture = Fixture::new(3);
    let left = fixture.io.allocate().unwrap();
    let right = fixture.io.allocate().unwrap();
    let middle = Bound::Key(Key {
        term: 2,
        owner: OwnerId(2),
    });
    fixture.node.height = 1;
    fixture.node.lo = Bound::Minus;
    fixture.node.hi = Bound::Plus;
    fixture.node.body = Body::Branch(vec![
        tc::Router {
            lo: Bound::Minus,
            hi: middle,
            born: 0,
            end: tc::OPEN_END,
            child: left,
        },
        tc::Router {
            lo: middle,
            hi: Bound::Plus,
            born: 0,
            end: tc::OPEN_END,
            child: right,
        },
    ]);
    fixture.authenticate_node();
    let mut dictionaries = DictionaryCache::default();
    let prepared = prepare_temporal(
        &mut fixture.io,
        &fixture.manifest,
        fixture.node.id,
        &mut dictionaries,
    )
    .unwrap();
    assert_eq!(
        prepared.intervals,
        vec![json!({
            "type":"epoch", "born":0, "end":7, "live":2, "branch_partition":true,
        })]
    );
    let expected_bound =
        json!({"kind":"key", "term":2, "owner_key_hex":hex(&fixture.middle_owner)});
    let expected = [
        json!({"type":"branch", "child":left, "lo":{"kind":"minus"}, "hi":expected_bound,
            "born":0, "end":tc::OPEN_END, "height":0}),
        json!({"type":"branch", "child":right, "lo":expected_bound, "hi":{"kind":"plus"},
            "born":0, "end":tc::OPEN_END, "height":0}),
    ];
    for (cursor, row) in expected.iter().enumerate() {
        let req = request(fixture.node.id, cursor, 1, 1024);
        let result = temporal_response(
            &mut fixture.io,
            &fixture.manifest,
            &req,
            &prepared,
            &mut dictionaries,
        )
        .unwrap();
        assert_eq!(result["rows"], json!([row]));
        assert_eq!(result["refs"], json!([]));
    }
    let mut invalid_allocator = fixture.manifest.clone();
    invalid_allocator.next_page = right;
    let req = request(fixture.node.id, 1, 1, 1024);
    assert!(
        temporal_response(
            &mut fixture.io,
            &invalid_allocator,
            &req,
            &prepared,
            &mut dictionaries
        )
        .is_err()
    );
    let Body::Branch(rows) = &mut fixture.node.body else {
        unreachable!()
    };
    rows[0].hi = Bound::Key(Key {
        term: 2,
        owner: OwnerId(1),
    });
    rows[1].lo = Bound::Key(Key {
        term: 2,
        owner: OwnerId(3),
    });
    fixture.authenticate_node();
    let error = prepare_temporal(
        &mut fixture.io,
        &fixture.manifest,
        fixture.node.id,
        &mut DictionaryCache::default(),
    )
    .err()
    .unwrap();
    assert!(error.contains("gap/overlap"));
}

#[test]
fn owner_cache_reuses_exact_binding_and_rejects_changed_roots() {
    let mut fixture = Fixture::new(3);
    let mut cache = DictionaryCache::default();
    let t = fixture.manifest.temporal.as_ref().unwrap();
    assert_eq!(
        cache.owner(&mut fixture.io, t, OwnerId(2)).unwrap(),
        fixture.middle_owner
    );
    let reads: usize = fixture.io.reads.values().sum();
    assert_eq!(
        cache.owner(&mut fixture.io, t, OwnerId(2)).unwrap(),
        fixture.middle_owner
    );
    assert_eq!(fixture.io.reads.values().sum::<usize>(), reads);
    assert_eq!((cache.owner_hits, cache.owner_misses), (1, 1));
    for selector in 0..4 {
        let mut changed = t.clone();
        match selector {
            0 => changed.owner_keys = None,
            1 => changed.compact.owners.by_id = None,
            2 => changed.compact.owners.by_digest = None,
            _ => changed.compact.owners.next_id = 2,
        }
        assert!(cache.owner(&mut fixture.io, &changed, OwnerId(2)).is_err());
        assert!(cache.owners.is_empty());
        assert_eq!(cache.owner_bytes, 0);
        assert_eq!(
            cache.owner(&mut fixture.io, t, OwnerId(2)).unwrap(),
            fixture.middle_owner
        );
    }
}

#[test]
fn compact_cache_keeps_term_and_target_bindings_and_value_kinds() {
    let mut fixture = Fixture::new(3);
    let t = fixture.manifest.temporal.as_ref().unwrap();
    let mut cache = DictionaryCache::default();
    cache.term(&mut fixture.io, t, 2).unwrap();
    assert_eq!(
        cache
            .value(&mut fixture.io, t, 2, ValueId::PRESENCE)
            .unwrap(),
        [1; 32]
    );
    assert_eq!(
        cache.value(&mut fixture.io, t, 1, ValueId(2)).unwrap(),
        fixture.target_hash
    );
    let reads: usize = fixture.io.reads.values().sum();
    cache.term(&mut fixture.io, t, 2).unwrap();
    cache.value(&mut fixture.io, t, 1, ValueId(2)).unwrap();
    assert_eq!(fixture.io.reads.values().sum::<usize>(), reads);
    assert!(
        cache
            .value(&mut fixture.io, t, 1, ValueId::PRESENCE)
            .is_err()
    );
    assert!(cache.value(&mut fixture.io, t, 2, ValueId(2)).is_err());
    let mut changed = t.clone();
    changed.terms = None;
    assert!(cache.term(&mut fixture.io, &changed, 2).is_err());
    assert!(
        cache
            .value(&mut fixture.io, &changed, 1, ValueId(2))
            .is_err()
    );
    cache.value(&mut fixture.io, t, 1, ValueId(2)).unwrap();
    changed = t.clone();
    changed.targets = None;
    assert!(
        cache
            .value(&mut fixture.io, &changed, 1, ValueId(2))
            .is_err()
    );
}

#[test]
fn owner_entry_pressure_evicts_facts_without_bypassing_authentication() {
    let mut fixture = Fixture::new(3);
    let t = fixture.manifest.temporal.as_ref().unwrap();
    let mut cache = DictionaryCache::default();
    cache.owner(&mut fixture.io, t, OwnerId(2)).unwrap();
    // Synthetic unused entries isolate capacity policy. The newly requested
    // owner below must still come through actual authenticated dictionary IO.
    cache.owners = (0..OWNER_CACHE_ENTRIES)
        .map(|n| (OwnerId(100 + n as u64), vec![0]))
        .collect();
    cache.owner_bytes = OWNER_CACHE_ENTRIES;
    let misses = cache.owner_misses;
    assert_eq!(
        cache.owner(&mut fixture.io, t, OwnerId(2)).unwrap(),
        fixture.middle_owner
    );
    assert_eq!(cache.owner_misses, misses + 1);
    assert_eq!(cache.owners.len(), 1);
    assert_eq!(cache.owner_bytes, fixture.middle_owner.len());
}

#[test]
fn owner_byte_pressure_is_independent_of_entry_limit() {
    let mut fixture = Fixture::new(3);
    let t = fixture.manifest.temporal.as_ref().unwrap();
    let mut cache = DictionaryCache::default();
    cache.owner(&mut fixture.io, t, OwnerId(2)).unwrap();
    let count = OWNER_CACHE_BYTES / tc::MAX_OWNER_BYTES;
    assert!(count < OWNER_CACHE_ENTRIES);
    cache.owners = (0..count)
        .map(|n| (OwnerId(100 + n as u64), vec![0; tc::MAX_OWNER_BYTES]))
        .collect();
    cache.owner_bytes = count * tc::MAX_OWNER_BYTES;
    assert_eq!(cache.owner_bytes, OWNER_CACHE_BYTES);
    assert_eq!(
        cache.owner(&mut fixture.io, t, OwnerId(2)).unwrap(),
        fixture.middle_owner
    );
    assert_eq!(cache.owners.len(), 1);
    assert_eq!(cache.owner_bytes, fixture.middle_owner.len());
    assert_eq!(
        cache.owner_bytes,
        cache.owners.values().map(Vec::len).sum::<usize>()
    );
}

#[test]
fn invalidation_discards_prepared_and_dictionary_authority() {
    let mut fixture = Fixture::new(3);
    let mut cache = Cache::default();
    cache.prepared = Some(
        prepare_temporal(
            &mut fixture.io,
            &fixture.manifest,
            fixture.node.id,
            &mut cache.dictionaries,
        )
        .unwrap(),
    );
    cache.manifest = Some(fixture.manifest.descriptor().unwrap());
    assert!(!cache.dictionaries.owners.is_empty());
    cache.invalidate();
    assert!(cache.prepared.is_none());
    assert!(cache.manifest.is_none());
    assert!(cache.dictionaries.owners.is_empty());
    assert_eq!(cache.dictionaries.owner_bytes, 0);
    assert!(cache.dictionaries.owner_binding.is_none());
    let raw = fixture.io.bodies.get_mut(&fixture.node.id).unwrap();
    *raw.last_mut().unwrap() ^= 1;
    assert!(
        prepare_temporal(
            &mut fixture.io,
            &fixture.manifest,
            fixture.node.id,
            &mut cache.dictionaries
        )
        .is_err()
    );
    assert!(cache.prepared.is_none());
}
