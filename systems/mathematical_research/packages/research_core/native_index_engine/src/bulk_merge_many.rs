//! Bounded binary-lexical multiway merge for retained construction.
//!
//! The cursor holds one key/hash/length binding and a consumed-key boundary per
//! input, never a complete run or opaque head values. `begin` authenticates the
//! retained heads and builds a callback-local heap once. Each subsequent step
//! touches only the selected inputs. Producers cannot mutate these queues during
//! that callback; an empty open input blocks every output until a later callback.
//!
//! The caller binds source/software/algorithm identities, admits a fresh output
//! stream, and commits consumed-input removal, output and cursor together. After
//! any error it discards both transaction and cursor/session. This module does
//! not commit, publish a scientific result, or replace independent qualification.
use crate::bulk_assembly::{BulkIo, MAX_WORK_KEY, MAX_WORK_VALUE, Result, WorkRow};
use crate::bulk_merge::DuplicatePolicy;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::cmp::Reverse;
use std::collections::BinaryHeap;

const PROFILE: &str = "rhx-bulk-merge-many-v2-compact";
// Matches Core's bounded execution fan-in, not the number of corpus records.
const MAX_INPUTS: usize = 16;

/// Construction-only byte ownership: JSON strings contain exactly two lowercase
/// hex characters per byte. Typed string decoding rejects the former numeric
/// arrays without allocating one JSON value per key byte.
pub(crate) mod compact_bytes {
    use super::MAX_WORK_KEY;
    use serde::{Deserialize, Deserializer, Serialize, Serializer};

    fn encode(bytes: &[u8]) -> std::result::Result<String, &'static str> {
        if bytes.len() > MAX_WORK_KEY {
            return Err("compact merge key exceeds legal work envelope");
        }
        let mut encoded = String::new();
        encoded
            .try_reserve_exact(bytes.len() * 2)
            .map_err(|_| "cannot reserve compact merge key encoding")?;
        const HEX: &[u8; 16] = b"0123456789abcdef";
        for &byte in bytes {
            encoded.push(HEX[(byte >> 4) as usize] as char);
            encoded.push(HEX[(byte & 15) as usize] as char);
        }
        Ok(encoded)
    }

    fn decode(encoded: &str) -> std::result::Result<Vec<u8>, &'static str> {
        if encoded.len() > MAX_WORK_KEY * 2
            || encoded.len() % 2 != 0
            || !encoded
                .bytes()
                .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
        {
            return Err("compact merge key is not bounded canonical lowercase hex");
        }
        let mut bytes = Vec::new();
        bytes
            .try_reserve_exact(encoded.len() / 2)
            .map_err(|_| "cannot reserve compact merge key")?;
        let nibble = |byte: u8| match byte {
            b'0'..=b'9' => byte - b'0',
            _ => byte - b'a' + 10,
        };
        for pair in encoded.as_bytes().chunks_exact(2) {
            bytes.push((nibble(pair[0]) << 4) | nibble(pair[1]));
        }
        Ok(bytes)
    }

    pub fn serialize<S: Serializer>(
        bytes: &[u8],
        serializer: S,
    ) -> std::result::Result<S::Ok, S::Error> {
        let encoded = encode(bytes).map_err(<S::Error as serde::ser::Error>::custom)?;
        serializer.serialize_str(&encoded)
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(
        deserializer: D,
    ) -> std::result::Result<Vec<u8>, D::Error> {
        let encoded = String::deserialize(deserializer)?;
        decode(&encoded).map_err(<D::Error as serde::de::Error>::custom)
    }

    pub mod optional {
        use super::*;

        pub fn serialize<S: Serializer>(
            bytes: &Option<Vec<u8>>,
            serializer: S,
        ) -> std::result::Result<S::Ok, S::Error> {
            let encoded = bytes
                .as_deref()
                .map(encode)
                .transpose()
                .map_err(<S::Error as serde::ser::Error>::custom)?;
            encoded.serialize(serializer)
        }

        pub fn deserialize<'de, D: Deserializer<'de>>(
            deserializer: D,
        ) -> std::result::Result<Option<Vec<u8>>, D::Error> {
            Option::<String>::deserialize(deserializer)?
                .map(|encoded| decode(&encoded))
                .transpose()
                .map_err(<D::Error as serde::de::Error>::custom)
        }
    }
}

mod bounded_sequence {
    use super::MAX_INPUTS;
    use serde::de::{Error, SeqAccess, Visitor};
    use serde::{Deserialize, Deserializer};
    use std::{fmt, marker::PhantomData};

    // SeqAccess detects EOF before calling this decoder. If another element is
    // present, reject it without allocating or decoding any of its contents.
    struct RejectExtra;
    impl<'de> Deserialize<'de> for RejectExtra {
        fn deserialize<D: Deserializer<'de>>(_: D) -> Result<Self, D::Error> {
            Err(D::Error::custom(
                "compact merge sequence exceeds execution fan-in",
            ))
        }
    }

    struct Bounded<T>(PhantomData<T>);
    impl<'de, T: Deserialize<'de>> Visitor<'de> for Bounded<T> {
        type Value = Vec<T>;

        fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
            write!(
                formatter,
                "a sequence of at most {MAX_INPUTS} merge entries"
            )
        }

        fn visit_seq<A: SeqAccess<'de>>(self, mut sequence: A) -> Result<Vec<T>, A::Error> {
            if sequence.size_hint().is_some_and(|count| count > MAX_INPUTS) {
                return Err(A::Error::custom(
                    "compact merge sequence exceeds execution fan-in",
                ));
            }
            let mut values = Vec::new();
            values
                .try_reserve_exact(MAX_INPUTS)
                .map_err(|_| A::Error::custom("cannot reserve bounded merge sequence"))?;
            while values.len() < MAX_INPUTS {
                match sequence.next_element()? {
                    Some(value) => values.push(value),
                    None => return Ok(values),
                }
            }
            let _ = sequence.next_element::<RejectExtra>()?;
            Ok(values)
        }
    }

    pub fn deserialize<'de, D: Deserializer<'de>, T: Deserialize<'de>>(
        deserializer: D,
    ) -> Result<Vec<T>, D::Error> {
        deserializer.deserialize_seq(Bounded(PhantomData))
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Head {
    #[serde(with = "compact_bytes")]
    key: Vec<u8>,
    value_digest: [u8; 32],
    value_bytes: usize,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    #[serde(with = "compact_bytes")]
    prefix: Vec<u8>,
    #[serde(with = "compact_bytes::optional")]
    last_consumed: Option<Vec<u8>>,
    head: Option<Head>,
    closed_and_empty: bool,
    consumed: u64,
}

impl Input {
    fn waiting(&self) -> bool {
        self.head.is_none() && !self.closed_and_empty
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MergeManyCursor {
    profile: String,
    #[serde(deserialize_with = "bounded_sequence::deserialize")]
    inputs: Vec<Input>,
    #[serde(with = "compact_bytes")]
    output_prefix: Vec<u8>,
    policy: DuplicatePolicy,
    max_cursor_bytes: usize,
    admitted_cursor_bytes: usize,
    initialized: bool,
    #[serde(with = "compact_bytes::optional")]
    last_output_key: Option<Vec<u8>>,
    pub complete: bool,
    pub rows_written: u64,
    pub duplicates_collapsed: u64,
    #[serde(deserialize_with = "bounded_sequence::deserialize")]
    pub waiting: Vec<usize>,
}

fn fail(message: &str) -> String {
    format!("rhx bulk multiway merge: {message}")
}

fn plus(a: usize, b: usize) -> Result<usize> {
    a.checked_add(b)
        .ok_or_else(|| fail("resource envelope overflow"))
}

fn json_bytes(length: usize) -> Result<usize> {
    length
        .checked_mul(2)
        .and_then(|value| value.checked_add(2))
        .ok_or_else(|| fail("resource envelope overflow"))
}

/// Conservative upper bound for the serialized cursor, including TWO complete
/// legal work keys per input (head and last consumed), namespace, digest, counts,
/// waiting ordinal, and the last output key. A compact byte costs exactly two
/// JSON hex characters. Fixed allowances cover field names, punctuation and
/// maximum decimal integer widths; no opaque value is serialized. This cursor
/// envelope does not replace the caller's aggregate callback memory admission.
fn cursor_bound<'a>(
    prefixes: impl Iterator<Item = &'a [u8]>,
    output_prefix: &[u8],
) -> Result<usize> {
    let mut bytes = plus(1024, json_bytes(output_prefix.len())?)?;
    bytes = plus(bytes, json_bytes(MAX_WORK_KEY)?)?;
    for prefix in prefixes {
        bytes = plus(bytes, 1024)?;
        bytes = plus(bytes, json_bytes(prefix.len())?)?;
        bytes = plus(bytes, json_bytes(MAX_WORK_KEY)?)?;
        bytes = plus(bytes, json_bytes(MAX_WORK_KEY)?)?;
    }
    Ok(bytes)
}

fn copy_key(key: &[u8]) -> Result<Vec<u8>> {
    let mut result = Vec::new();
    result
        .try_reserve_exact(key.len())
        .map_err(|_| fail("cannot reserve bounded key"))?;
    result.extend_from_slice(key);
    Ok(result)
}

fn check_names<'a>(
    prefixes: impl Iterator<Item = &'a [u8]>,
    output: &'a [u8],
    count: usize,
) -> Result<()> {
    if !(1..=MAX_INPUTS).contains(&count) {
        return Err(fail("input count is outside admitted execution fan-in"));
    }
    let mut names = Vec::new();
    names
        .try_reserve_exact(plus(count, 1)?)
        .map_err(|_| fail("cannot reserve namespace admission"))?;
    names.extend(prefixes);
    names.push(output);
    for prefix in &names {
        if prefix.is_empty()
            || prefix.len() > MAX_WORK_KEY
            || crate::bulk_assembly::prefix_end(prefix).is_none()
        {
            return Err(fail(
                "stream namespace is empty, too large or has no finite upper bound",
            ));
        }
    }
    names.sort_unstable();
    if names.windows(2).any(|pair| pair[1].starts_with(pair[0])) {
        return Err(fail(
            "input and output stream namespaces must be pairwise disjoint",
        ));
    }
    Ok(())
}

impl MergeManyCursor {
    pub fn new(
        input_prefixes: Vec<Vec<u8>>,
        output_prefix: Vec<u8>,
        policy: DuplicatePolicy,
        max_cursor_bytes: usize,
    ) -> Result<Self> {
        let admitted_cursor_bytes =
            cursor_bound(input_prefixes.iter().map(Vec::as_slice), &output_prefix)?;
        if max_cursor_bytes == 0 || admitted_cursor_bytes > max_cursor_bytes {
            return Err(fail("fan-in exceeds admitted cursor byte envelope"));
        }
        check_names(
            input_prefixes.iter().map(Vec::as_slice),
            &output_prefix,
            input_prefixes.len(),
        )?;
        let mut inputs = Vec::new();
        inputs
            .try_reserve_exact(input_prefixes.len())
            .map_err(|_| fail("cannot reserve admitted input heads"))?;
        for prefix in input_prefixes {
            inputs.push(Input {
                prefix,
                last_consumed: None,
                head: None,
                closed_and_empty: false,
                consumed: 0,
            });
        }
        Ok(Self {
            profile: PROFILE.into(),
            inputs,
            output_prefix,
            policy,
            max_cursor_bytes,
            admitted_cursor_bytes,
            initialized: false,
            last_output_key: None,
            complete: false,
            rows_written: 0,
            duplicates_collapsed: 0,
            waiting: Vec::new(),
        })
    }

    pub fn progress(&self) -> serde_json::Value {
        serde_json::json!({
            "complete": self.complete,
            "input_consumed": self.inputs.iter().map(|input| input.consumed).collect::<Vec<_>>(),
            "rows_written": self.rows_written,
            "duplicates_collapsed": self.duplicates_collapsed,
            "waiting": self.waiting,
        })
    }

    pub(crate) fn admitted_cursor_bytes(&self) -> Result<usize> {
        self.check()?;
        Ok(self.admitted_cursor_bytes)
    }

    fn check(&self) -> Result<()> {
        if self.profile != PROFILE
            || self.max_cursor_bytes == 0
            || self.admitted_cursor_bytes > self.max_cursor_bytes
            || self.admitted_cursor_bytes
                != cursor_bound(
                    self.inputs.iter().map(|input| input.prefix.as_slice()),
                    &self.output_prefix,
                )?
        {
            return Err(fail("cursor profile or admitted resource envelope differs"));
        }
        check_names(
            self.inputs.iter().map(|input| input.prefix.as_slice()),
            &self.output_prefix,
            self.inputs.len(),
        )?;
        let mut total = 0u64;
        let mut waiting = self.waiting.iter();
        for (index, input) in self.inputs.iter().enumerate() {
            total = total
                .checked_add(input.consumed)
                .ok_or_else(|| fail("input progress overflow"))?;
            if (input.consumed == 0) != input.last_consumed.is_none()
                || input
                    .last_consumed
                    .as_ref()
                    .is_some_and(|key| !key.starts_with(&input.prefix) || key.len() > MAX_WORK_KEY)
                || (input.closed_and_empty && input.head.is_some())
            {
                return Err(fail("input checkpoint boundary differs"));
            }
            if let Some(head) = &input.head {
                if !head.key.starts_with(&input.prefix)
                    || head.key.len() > MAX_WORK_KEY
                    || head.value_bytes > MAX_WORK_VALUE
                    || input
                        .last_consumed
                        .as_ref()
                        .is_some_and(|last| head.key <= *last)
                    || self
                        .last_output_key
                        .as_ref()
                        .is_some_and(|last| head.key[input.prefix.len()..] <= last[..])
                {
                    return Err(fail("retained head envelope or ordering differs"));
                }
            }
            if self.initialized && input.waiting() && waiting.next() != Some(&index) {
                return Err(fail("waiting input indexes differ from retained heads"));
            }
            if !self.initialized
                && (input.head.is_some() || input.closed_and_empty || input.consumed != 0)
            {
                return Err(fail("uninitialized cursor contains input progress"));
            }
        }
        if waiting.next().is_some()
            || self.rows_written.checked_add(self.duplicates_collapsed) != Some(total)
            || (self.rows_written == 0) != self.last_output_key.is_none()
            || self.last_output_key.as_ref().is_some_and(|key| {
                self.output_prefix
                    .len()
                    .checked_add(key.len())
                    .is_none_or(|length| length > MAX_WORK_KEY)
            })
            || (self.complete
                && (!self.initialized || self.inputs.iter().any(|input| !input.closed_and_empty)))
        {
            return Err(fail("cursor completion, order or progress differs"));
        }
        Ok(())
    }
}

fn stopped<I: BulkIo + ?Sized>(io: &I) -> Result<()> {
    if io.canceled() {
        Err(fail("canceled before work unit"))
    } else {
        Ok(())
    }
}

/// Read the actual queue minimum, not an `after` hint which could conceal an
/// illegally refilled earlier key. Values are authenticated, used and dropped;
/// they are never retained in the per-input heap.
fn poll<I: BulkIo + ?Sized>(io: &mut I, input: &mut Input) -> Result<Option<WorkRow>> {
    stopped(io)?;
    let next = io.next_work(&input.prefix, None)?;
    match next {
        Some((key, value)) => {
            if input.closed_and_empty {
                return Err(fail("input received a row after closed EOF"));
            }
            if !key.starts_with(&input.prefix)
                || key.len() > MAX_WORK_KEY
                || value.len() > MAX_WORK_VALUE
            {
                return Err(fail("input row escaped its namespace or bounded envelope"));
            }
            if input
                .last_consumed
                .as_ref()
                .is_some_and(|last| key <= *last)
            {
                return Err(fail("input ordering regressed or repeated a consumed key"));
            }
            let mut hash = Sha256::new();
            hash.update(b"rhx.bulk-merge-many-head.v1\0");
            hash.update(&value);
            let value_digest: [u8; 32] = hash.finalize().into();
            if let Some(head) = &input.head {
                if head.key != key
                    || head.value_bytes != value.len()
                    || head.value_digest != value_digest
                {
                    return Err(fail(
                        "unconsumed input head changed or was preceded by a new row",
                    ));
                }
            } else {
                input.head = Some(Head {
                    key: copy_key(&key)?,
                    value_digest,
                    value_bytes: value.len(),
                });
            }
            Ok(Some((key, value)))
        }
        None => {
            if input.head.is_some() {
                return Err(fail("unconsumed input head disappeared"));
            }
            let closed = io.stream_finished(&input.prefix)?;
            if input.closed_and_empty && !closed {
                return Err(fail("closed input stream was reopened"));
            }
            input.closed_and_empty = closed;
            if !closed {
                io.request_input(&input.prefix);
            }
            Ok(None)
        }
    }
}

/// Heap storage is O(admitted fan-in), with at most one logical key per input.
/// The coordinator must also account for this native key copy, cursor decoding,
/// adapter buffering and at most two MAX_WORK_VALUE opaque values. None depends
/// on the total run size. Borrowing the cursor prevents replacing it underneath
/// the callback's authenticated session.
pub struct MergeSession<'a> {
    cursor: &'a mut MergeManyCursor,
    heap: BinaryHeap<Reverse<(Vec<u8>, usize)>>,
    matching: Vec<usize>,
}

pub fn begin<'a, I: BulkIo + ?Sized>(
    io: &mut I,
    cursor: &'a mut MergeManyCursor,
) -> Result<MergeSession<'a>> {
    stopped(io)?;
    cursor.check()?;
    if !cursor.initialized {
        if io.next_work(&cursor.output_prefix, None)?.is_some() {
            return Err(fail("output namespace is occupied by input work"));
        }
        cursor.initialized = true;
    }
    cursor.waiting.clear();
    cursor
        .waiting
        .try_reserve_exact(cursor.inputs.len())
        .map_err(|_| fail("cannot reserve admitted waiting indexes"))?;
    let mut heap = BinaryHeap::new();
    heap.try_reserve_exact(cursor.inputs.len())
        .map_err(|_| fail("cannot reserve admitted merge heap"))?;
    let mut matching = Vec::new();
    matching
        .try_reserve_exact(cursor.inputs.len())
        .map_err(|_| fail("cannot reserve admitted duplicate input indexes"))?;
    for (index, input) in cursor.inputs.iter_mut().enumerate() {
        // Reopening authenticates every held head and explicit EOF once. Even a
        // completed cursor rejects subsequently replaced/reopened inputs.
        poll(io, input)?;
        if let Some(head) = &input.head {
            heap.push(Reverse((copy_key(&head.key[input.prefix.len()..])?, index)));
        } else if input.waiting() {
            cursor.waiting.push(index);
        }
    }
    Ok(MergeSession {
        cursor,
        heap,
        matching,
    })
}

impl MergeSession<'_> {
    /// Emit one strictly ordered logical key, consuming all matching input heads
    /// only under the selected duplicate policy. A wait is not EOF; callers yield
    /// and start a fresh callback after supplying requested input.
    pub fn step<I: BulkIo + ?Sized>(&mut self, io: &mut I) -> Result<bool> {
        stopped(io)?;
        if self.cursor.complete {
            return Ok(true);
        }
        if let Some(&index) = self.cursor.waiting.first() {
            io.request_input(&self.cursor.inputs[index].prefix);
            return Ok(false);
        }
        let Some(Reverse((logical_key, selected))) = self.heap.pop() else {
            io.finish_stream(&self.cursor.output_prefix)?;
            self.cursor.complete = true;
            return Ok(true);
        };
        if self
            .cursor
            .output_prefix
            .len()
            .checked_add(logical_key.len())
            .is_none_or(|length| length > MAX_WORK_KEY)
            || self
                .cursor
                .last_output_key
                .as_ref()
                .is_some_and(|last| last >= &logical_key)
        {
            return Err(fail("output key envelope or strict ordering differs"));
        }
        let (_, selected_value) = poll(io, &mut self.cursor.inputs[selected])?
            .ok_or_else(|| fail("selected input head absent"))?;
        self.matching.clear();
        self.matching.push(selected);
        while self
            .heap
            .peek()
            .is_some_and(|Reverse((key, _))| key == &logical_key)
        {
            stopped(io)?;
            if self.cursor.policy == DuplicatePolicy::Reject {
                return Err(fail("duplicate logical key across merge inputs"));
            }
            let Reverse((_, index)) = self.heap.pop().unwrap();
            let (_, value) = poll(io, &mut self.cursor.inputs[index])?
                .ok_or_else(|| fail("matching input head absent"))?;
            if selected_value != value {
                return Err(fail("duplicate logical key has differing opaque values"));
            }
            self.matching.push(index);
        }
        let rows_written = self
            .cursor
            .rows_written
            .checked_add(1)
            .ok_or_else(|| fail("output progress overflow"))?;
        let duplicates_collapsed = self
            .cursor
            .duplicates_collapsed
            .checked_add((self.matching.len() - 1) as u64)
            .ok_or_else(|| fail("duplicate progress overflow"))?;
        io.emit_stream(&self.cursor.output_prefix, &logical_key, &selected_value)?;
        for &index in &self.matching {
            stopped(io)?;
            let input = &mut self.cursor.inputs[index];
            let head = input
                .head
                .take()
                .ok_or_else(|| fail("cannot consume an absent head"))?;
            let consumed = input
                .consumed
                .checked_add(1)
                .ok_or_else(|| fail("input progress overflow"))?;
            io.remove_work(&head.key)?;
            input.last_consumed = Some(head.key);
            input.consumed = consumed;
        }
        self.cursor.last_output_key = Some(logical_key);
        self.cursor.rows_written = rows_written;
        self.cursor.duplicates_collapsed = duplicates_collapsed;
        // Tie ordering in the heap makes matching input indexes ascending, so
        // the persisted waiting vector has a canonical order without a sort.
        for &index in &self.matching {
            let input = &mut self.cursor.inputs[index];
            poll(io, input)?;
            if let Some(head) = &input.head {
                self.heap
                    .push(Reverse((copy_key(&head.key[input.prefix.len()..])?, index)));
            } else if input.waiting() {
                self.cursor.waiting.push(index);
            }
        }
        Ok(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{bulk_assembly, pages};
    use std::collections::{BTreeMap, BTreeSet};

    #[derive(Debug, PartialEq, Serialize, Deserialize)]
    #[serde(deny_unknown_fields)]
    struct CompactBytesFixture {
        #[serde(with = "compact_bytes")]
        key: Vec<u8>,
        #[serde(with = "compact_bytes::optional")]
        optional: Option<Vec<u8>>,
    }

    #[test]
    fn compact_bytes_roundtrip_binary_empty_and_null() {
        for (fixture, encoded) in [
            (
                CompactBytesFixture {
                    key: vec![0, 1, 15, 16, 127, 128, 255],
                    optional: Some(vec![0, 255]),
                },
                r#"{"key":"00010f107f80ff","optional":"00ff"}"#,
            ),
            (
                CompactBytesFixture {
                    key: vec![],
                    optional: Some(vec![]),
                },
                r#"{"key":"","optional":""}"#,
            ),
            (
                CompactBytesFixture {
                    key: vec![],
                    optional: None,
                },
                r#"{"key":"","optional":null}"#,
            ),
        ] {
            assert_eq!(serde_json::to_string(&fixture).unwrap(), encoded);
            assert_eq!(
                serde_json::from_str::<CompactBytesFixture>(encoded).unwrap(),
                fixture
            );
        }
    }

    #[test]
    fn compact_bytes_reject_legacy_arrays_noncanonical_and_unbounded_strings() {
        for encoded in [
            r#"{"key":[0,255],"optional":null}"#,
            r#"{"key":"00","optional":[0,255]}"#,
            r#"{"key":"aF","optional":null}"#,
            r#"{"key":"0","optional":null}"#,
            r#"{"key":"0g","optional":null}"#,
            r#"{"key":"é","optional":null}"#,
            r#"{"key":null,"optional":null}"#,
            r#"{"key":0,"optional":null}"#,
            r#"{"key":"00","optional":true}"#,
            r#"{"key":"00","optional":"FF"}"#,
            r#"{"key":"00","optional":"f"}"#,
            r#"{"key":"00","optional":"gg"}"#,
            r#"{"key":"00","key":"00","optional":null}"#,
            r#"{"key":"00","optional":null,"optional":null}"#,
            r#"{"key":"00","optional":null,"extra":0}"#,
        ] {
            assert!(serde_json::from_str::<CompactBytesFixture>(encoded).is_err());
        }
        let maximum = CompactBytesFixture {
            key: vec![255; MAX_WORK_KEY],
            optional: None,
        };
        let encoded = serde_json::to_vec(&maximum).unwrap();
        assert_eq!(
            serde_json::from_slice::<CompactBytesFixture>(&encoded).unwrap(),
            maximum
        );
        let oversized = "00".repeat(MAX_WORK_KEY + 1);
        for document in [
            format!(r#"{{"key":"{oversized}","optional":null}}"#),
            format!(r#"{{"key":"","optional":"{oversized}"}}"#),
        ] {
            assert!(serde_json::from_str::<CompactBytesFixture>(&document).is_err());
        }
        assert!(
            serde_json::to_vec(&CompactBytesFixture {
                key: vec![0; MAX_WORK_KEY + 1],
                optional: None,
            })
            .is_err()
        );
    }

    #[derive(Clone, Default)]
    struct Memory {
        work: BTreeMap<Vec<u8>, Vec<u8>>,
        input_closed: BTreeSet<Vec<u8>>,
        output_closed: BTreeSet<Vec<u8>>,
        output: Vec<(Vec<u8>, Vec<u8>)>,
        requested: BTreeSet<Vec<u8>>,
        polls: BTreeMap<Vec<u8>, usize>,
        canceled: bool,
        fail_remove: Option<Vec<u8>>,
    }

    impl pages::PageIo for Memory {
        fn get(&mut self, _: u64) -> Result<Vec<u8>> {
            Err("unexpected page read".into())
        }
        fn allocate(&mut self) -> Result<u64> {
            Err("unexpected page allocation".into())
        }
        fn put(&mut self, _: u64, _: Vec<u8>) -> Result<()> {
            Err("unexpected page write".into())
        }
        fn retire(&mut self, _: u64) -> Result<()> {
            Err("unexpected page retirement".into())
        }
    }

    impl BulkIo for Memory {
        fn get_work(&mut self, key: &[u8]) -> Result<Option<Vec<u8>>> {
            Ok(self.work.get(key).cloned())
        }
        fn put_work(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
            self.work.insert(key.to_vec(), value.to_vec());
            Ok(())
        }
        fn remove_work(&mut self, key: &[u8]) -> Result<()> {
            if self.fail_remove.as_deref() == Some(key) {
                return Err("injected input removal failure".into());
            }
            self.work.remove(key).ok_or("consumed input absent")?;
            Ok(())
        }
        fn next_work(&mut self, prefix: &[u8], after: Option<&[u8]>) -> Result<Option<WorkRow>> {
            *self.polls.entry(prefix.to_vec()).or_default() += 1;
            Ok(self
                .work
                .iter()
                .find(|(key, _)| {
                    key.starts_with(prefix) && after.is_none_or(|after| key.as_slice() > after)
                })
                .map(|(key, value)| (key.clone(), value.clone())))
        }
        fn prev_work(&mut self, _: &[u8], _: Option<&[u8]>) -> Result<Option<WorkRow>> {
            Err("unexpected reverse read".into())
        }
        fn stream_finished(&mut self, prefix: &[u8]) -> Result<bool> {
            Ok(self.input_closed.contains(prefix))
        }
        fn finish_stream(&mut self, prefix: &[u8]) -> Result<()> {
            if !self.output_closed.insert(prefix.to_vec()) {
                return Err("output already closed".into());
            }
            Ok(())
        }
        fn emit_stream(&mut self, prefix: &[u8], key: &[u8], value: &[u8]) -> Result<()> {
            if self.output_closed.contains(prefix) {
                return Err("output stream closed".into());
            }
            self.output.push((key.to_vec(), value.to_vec()));
            Ok(())
        }
        fn request_input(&mut self, prefix: &[u8]) {
            self.requested.insert(prefix.to_vec());
        }
        fn canceled(&self) -> bool {
            self.canceled
        }
    }

    fn cursor(prefixes: &[&[u8]], policy: DuplicatePolicy) -> MergeManyCursor {
        let prefixes: Vec<_> = prefixes.iter().map(|prefix| prefix.to_vec()).collect();
        let bound = cursor_bound(prefixes.iter().map(Vec::as_slice), b"out/").unwrap();
        MergeManyCursor::new(prefixes, b"out/".to_vec(), policy, bound).unwrap()
    }
    fn put(io: &mut Memory, prefix: &[u8], key: &[u8], value: &[u8]) {
        let mut full = prefix.to_vec();
        full.extend_from_slice(key);
        assert!(io.work.insert(full, value.to_vec()).is_none());
    }
    fn close(io: &mut Memory, prefix: &[u8]) {
        io.input_closed.insert(prefix.to_vec());
    }
    fn reopen(cursor: &mut MergeManyCursor) {
        let raw = bulk_assembly::encode(cursor).unwrap();
        assert!(raw.len() <= cursor.admitted_cursor_bytes);
        *cursor = bulk_assembly::decode(&raw).unwrap();
    }
    fn unit(io: &mut Memory, cursor: &mut MergeManyCursor) -> Result<bool> {
        begin(io, cursor)?.step(io)
    }
    fn finish(io: &mut Memory, cursor: &mut MergeManyCursor) {
        for _ in 0..100 {
            let done = unit(io, cursor).unwrap();
            reopen(cursor);
            if done {
                return;
            }
        }
        panic!("fixture did not finish");
    }

    #[test]
    fn cursor_uses_compact_strings_for_every_unbounded_byte_vector() {
        let mut io = Memory::default();
        put(&mut io, b"a/", b"a", b"first");
        put(&mut io, b"a/", b"z", b"last");
        close(&mut io, b"a/");
        let mut state = cursor(&[b"a/"], DuplicatePolicy::Reject);
        assert!(!unit(&mut io, &mut state).unwrap());
        let document = serde_json::to_value(&state).unwrap();
        assert_eq!(document["profile"], "rhx-bulk-merge-many-v2-compact");
        assert_eq!(document["inputs"][0]["prefix"], "612f");
        assert_eq!(document["inputs"][0]["last_consumed"], "612f61");
        assert_eq!(document["inputs"][0]["head"]["key"], "612f7a");
        assert_eq!(document["output_prefix"], "6f75742f");
        assert_eq!(document["last_output_key"], "61");
        assert!(document["inputs"][0]["head"]["value_digest"].is_array());
        let encoded = serde_json::to_vec(&state).unwrap();
        let restored: MergeManyCursor = serde_json::from_slice(&encoded).unwrap();
        restored.check().unwrap();
        assert_eq!(serde_json::to_vec(&restored).unwrap(), encoded);
        for path in [
            "/inputs/0/prefix",
            "/inputs/0/last_consumed",
            "/inputs/0/head/key",
            "/output_prefix",
            "/last_output_key",
        ] {
            let mut legacy = document.clone();
            *legacy.pointer_mut(path).unwrap() = serde_json::json!([97]);
            assert!(serde_json::from_value::<MergeManyCursor>(legacy).is_err());
        }
        let text = String::from_utf8(encoded).unwrap();
        let repeated_head =
            text.replacen(r#""key":"612f7a""#, r#""key":"612f7a","key":"612f7a""#, 1);
        assert_ne!(repeated_head, text);
        assert!(serde_json::from_str::<MergeManyCursor>(&repeated_head).is_err());
        let mut unknown = document;
        unknown["inputs"][0]["head"]["extra"] = serde_json::json!(0);
        assert!(serde_json::from_value::<MergeManyCursor>(unknown).is_err());
    }

    #[test]
    fn cursor_sequences_and_initialization_enforce_execution_fan_in() {
        let prefixes: Vec<Vec<u8>> = (0..MAX_INPUTS).map(|index| vec![index as u8 + 1]).collect();
        let mut state = MergeManyCursor::new(
            prefixes.clone(),
            b"out/".to_vec(),
            DuplicatePolicy::Reject,
            usize::MAX,
        )
        .unwrap();
        state.initialized = true;
        state.waiting = (0..MAX_INPUTS).collect();
        let encoded = serde_json::to_vec(&state).unwrap();
        let restored: MergeManyCursor = serde_json::from_slice(&encoded).unwrap();
        restored.check().unwrap();
        assert_eq!(restored.inputs.len(), MAX_INPUTS);
        assert_eq!(restored.waiting.len(), MAX_INPUTS);
        let document = serde_json::to_value(&state).unwrap();
        for field in ["inputs", "waiting"] {
            let mut excessive = document.clone();
            // A malformed seventeenth element must report the sequence bound,
            // not attempt to decode an Input/usize (or materialize its body).
            excessive[field]
                .as_array_mut()
                .unwrap()
                .push(serde_json::json!({"not_an_entry": [0, 1, 2]}));
            let encoded = serde_json::to_vec(&excessive).unwrap();
            assert!(
                serde_json::from_slice::<MergeManyCursor>(&encoded)
                    .unwrap_err()
                    .to_string()
                    .contains("sequence exceeds execution fan-in")
            );
            assert!(serde_json::from_value::<MergeManyCursor>(excessive).is_err());
        }
        let mut too_many = prefixes;
        too_many.push(vec![MAX_INPUTS as u8 + 1]);
        for prefixes in [vec![], too_many] {
            assert!(
                MergeManyCursor::new(
                    prefixes,
                    b"out/".to_vec(),
                    DuplicatePolicy::Reject,
                    usize::MAX,
                )
                .is_err()
            );
        }
    }

    #[test]
    fn binary_order_many_inputs_and_reopen_after_every_output() {
        let mut io = Memory::default();
        for (prefix, key) in [
            (b"a/", b"".as_slice()),
            (b"a/", &[0, 255]),
            (b"b/", &[0]),
            (b"c/", &[255]),
            (b"d/", &[128]),
        ] {
            put(&mut io, prefix, key, key);
            close(&mut io, prefix);
        }
        let mut state = cursor(&[b"a/", b"b/", b"c/", b"d/"], DuplicatePolicy::Reject);
        finish(&mut io, &mut state);
        assert_eq!(
            io.output
                .iter()
                .map(|(key, _)| key.clone())
                .collect::<Vec<_>>(),
            vec![vec![], vec![0], vec![0, 255], vec![128], vec![255]]
        );
        assert_eq!(
            state.progress()["input_consumed"],
            serde_json::json!([2, 1, 1, 1])
        );
        assert!(io.work.is_empty());
        assert!(io.output_closed.contains(b"out/".as_slice()));
        assert!(unit(&mut io, &mut state).unwrap());
    }

    #[test]
    fn heap_session_does_not_repoll_unselected_heads_per_output() {
        let mut io = Memory::default();
        for key in [b"a", b"b", b"c"] {
            put(&mut io, b"left/", key, key);
        }
        put(&mut io, b"right/", b"z", b"Z");
        close(&mut io, b"left/");
        close(&mut io, b"right/");
        let mut state = cursor(&[b"left/", b"right/"], DuplicatePolicy::Reject);
        {
            let mut session = begin(&mut io, &mut state).unwrap();
            for _ in 0..3 {
                assert!(!session.step(&mut io).unwrap());
            }
            assert_eq!(io.polls[b"right/".as_slice()], 1);
            assert_eq!(io.polls[b"left/".as_slice()], 7);
        }
        reopen(&mut state);
        finish(&mut io, &mut state);
        assert_eq!(state.rows_written, 4);
    }

    #[test]
    fn open_input_waits_without_output_then_can_be_refilled() {
        let mut io = Memory::default();
        put(&mut io, b"b/", b"b", b"B");
        close(&mut io, b"b/");
        let mut state = cursor(&[b"a/", b"b/", b"c/"], DuplicatePolicy::Reject);
        assert!(!unit(&mut io, &mut state).unwrap());
        assert_eq!(state.waiting, vec![0, 2]);
        assert!(io.output.is_empty());
        reopen(&mut state);
        put(&mut io, b"a/", b"a", b"A");
        close(&mut io, b"a/");
        close(&mut io, b"c/");
        assert!(!unit(&mut io, &mut state).unwrap());
        assert_eq!(io.output.pop().unwrap().0, b"a");
        reopen(&mut state);
        finish(&mut io, &mut state);
        assert_eq!(io.output.pop().unwrap().0, b"b");
        assert_eq!(state.rows_written, 2);
    }

    #[test]
    fn duplicates_across_all_heads_require_identical_complete_values() {
        for (policy, third, success) in [
            (DuplicatePolicy::RequireIdentical, b"same".as_slice(), true),
            (
                DuplicatePolicy::RequireIdentical,
                b"same\0".as_slice(),
                false,
            ),
            (DuplicatePolicy::Reject, b"same".as_slice(), false),
        ] {
            let mut io = Memory::default();
            for (prefix, value) in [
                (b"a/", b"same".as_slice()),
                (b"b/", b"same".as_slice()),
                (b"c/", third),
            ] {
                put(&mut io, prefix, b"key", value);
                close(&mut io, prefix);
            }
            let mut state = cursor(&[b"a/", b"b/", b"c/"], policy);
            if success {
                finish(&mut io, &mut state);
                assert_eq!((state.rows_written, state.duplicates_collapsed), (1, 2));
                assert_eq!(io.output, vec![(b"key".to_vec(), b"same".to_vec())]);
            } else {
                assert!(unit(&mut io, &mut state).is_err());
                assert!(io.output.is_empty());
                assert_eq!(io.work.len(), 3);
            }
        }
    }

    #[test]
    fn changed_disappeared_or_preceded_head_is_rejected_on_reopen() {
        for mutation in 0..4 {
            let mut io = Memory::default();
            put(&mut io, b"a/", b"m", b"value");
            let mut state = cursor(&[b"a/", b"b/"], DuplicatePolicy::Reject);
            assert!(!unit(&mut io, &mut state).unwrap());
            reopen(&mut state);
            match mutation {
                0 => {
                    io.work.insert(b"a/m".to_vec(), b"other".to_vec());
                }
                1 => {
                    io.work.insert(b"a/m".to_vec(), b"value\0".to_vec());
                }
                2 => {
                    io.work.remove(b"a/m".as_slice());
                }
                _ => put(&mut io, b"a/", b"a", b"preceding"),
            }
            assert!(begin(&mut io, &mut state).is_err());
            assert!(io.output.is_empty());
        }
    }

    #[test]
    fn refilled_source_cannot_repeat_or_regress_and_eof_cannot_reopen() {
        for key in [b"a", b"m"] {
            let mut io = Memory::default();
            put(&mut io, b"a/", b"m", b"M");
            let mut state = cursor(&[b"a/"], DuplicatePolicy::Reject);
            assert!(!unit(&mut io, &mut state).unwrap());
            reopen(&mut state);
            put(&mut io, b"a/", key, b"bad");
            assert!(begin(&mut io, &mut state).is_err());
        }
        for append in [false, true] {
            let mut io = Memory::default();
            close(&mut io, b"a/");
            let mut state = cursor(&[b"a/"], DuplicatePolicy::Reject);
            assert!(unit(&mut io, &mut state).unwrap());
            reopen(&mut state);
            if append {
                put(&mut io, b"a/", b"x", b"X");
            } else {
                io.input_closed.remove(b"a/".as_slice());
            }
            assert!(begin(&mut io, &mut state).is_err());
        }
    }

    #[test]
    fn large_opaque_value_keeps_cursor_bounded() {
        let mut io = Memory::default();
        put(&mut io, b"a/", b"large", &vec![255; MAX_WORK_VALUE]);
        let mut state = cursor(&[b"a/", b"b/"], DuplicatePolicy::Reject);
        assert!(!unit(&mut io, &mut state).unwrap());
        assert!(bulk_assembly::encode(&state).unwrap().len() < 2048);
        reopen(&mut state);
        close(&mut io, b"a/");
        close(&mut io, b"b/");
        finish(&mut io, &mut state);
        assert_eq!(io.output[0].1.len(), MAX_WORK_VALUE);
    }

    #[test]
    fn admission_uses_legal_key_bounds_and_rejects_namespace_overlap() {
        let prefixes = vec![b"a/".to_vec(), b"b/".to_vec()];
        let bound = cursor_bound(prefixes.iter().map(Vec::as_slice), b"out/").unwrap();
        assert!(
            MergeManyCursor::new(
                prefixes.clone(),
                b"out/".to_vec(),
                DuplicatePolicy::Reject,
                bound - 1
            )
            .is_err()
        );
        assert!(
            MergeManyCursor::new(prefixes, b"out/".to_vec(), DuplicatePolicy::Reject, bound)
                .is_ok()
        );
        for prefixes in [
            vec![b"a".to_vec(), b"ab".to_vec()],
            vec![b"same/".to_vec(), b"same/".to_vec()],
            vec![vec![]],
            vec![vec![255]],
        ] {
            assert!(
                MergeManyCursor::new(
                    prefixes,
                    b"out/".to_vec(),
                    DuplicatePolicy::Reject,
                    usize::MAX
                )
                .is_err()
            );
        }
        assert!(json_bytes(usize::MAX).is_err());
    }

    #[test]
    fn maximum_work_keys_fit_the_admitted_head_and_consumed_boundaries() {
        let mut first = vec![255; MAX_WORK_KEY - 2];
        *first.last_mut().unwrap() = 254;
        let second = vec![255; MAX_WORK_KEY - 2];
        let prefixes = vec![b"a/".to_vec()];
        let bound = cursor_bound(prefixes.iter().map(Vec::as_slice), b"o/").unwrap();
        let mut state =
            MergeManyCursor::new(prefixes, b"o/".to_vec(), DuplicatePolicy::Reject, bound).unwrap();
        let mut io = Memory::default();
        put(&mut io, b"a/", &first, b"first");
        put(&mut io, b"a/", &second, b"second");
        close(&mut io, b"a/");
        assert!(!unit(&mut io, &mut state).unwrap());
        assert_eq!(
            state.inputs[0].last_consumed.as_ref().unwrap().len(),
            MAX_WORK_KEY
        );
        assert_eq!(
            state.inputs[0].head.as_ref().unwrap().key.len(),
            MAX_WORK_KEY
        );
        reopen(&mut state);
        finish(&mut io, &mut state);
        assert_eq!(io.output[0].0, first);
        assert_eq!(io.output[1].0, second);
    }

    #[test]
    fn value_change_after_callback_admission_is_rejected_before_emission() {
        let mut io = Memory::default();
        put(&mut io, b"a/", b"key", b"first");
        close(&mut io, b"a/");
        let mut state = cursor(&[b"a/"], DuplicatePolicy::Reject);
        let mut session = begin(&mut io, &mut state).unwrap();
        io.work.insert(b"a/key".to_vec(), b"other".to_vec());
        assert!(session.step(&mut io).is_err());
        assert!(io.output.is_empty());
    }

    #[test]
    fn caller_rollback_restores_partial_effects_and_allows_exact_retry() {
        let mut io = Memory::default();
        for prefix in [b"a/", b"b/"] {
            put(&mut io, prefix, b"same", b"value");
            close(&mut io, prefix);
        }
        let mut state = cursor(&[b"a/", b"b/"], DuplicatePolicy::RequireIdentical);
        let before_io = io.clone();
        let before_state = state.clone();
        io.fail_remove = Some(b"b/same".to_vec());
        assert!(unit(&mut io, &mut state).is_err());
        assert_eq!(io.output.len(), 1);
        assert_eq!(io.work.len(), 1);
        // The integration owner discards this whole transaction and cursor.
        io = before_io;
        state = before_state;
        finish(&mut io, &mut state);
        assert_eq!((state.rows_written, state.duplicates_collapsed), (1, 1));
        assert_eq!(io.output, vec![(b"same".to_vec(), b"value".to_vec())]);
        assert!(io.work.is_empty());
    }

    #[test]
    fn canceled_and_failed_callbacks_require_no_partial_commit() {
        let mut io = Memory::default();
        let mut state = cursor(&[b"a/", b"b/"], DuplicatePolicy::RequireIdentical);
        io.canceled = true;
        let saved = bulk_assembly::encode(&state).unwrap();
        assert!(begin(&mut io, &mut state).is_err());
        assert_eq!(bulk_assembly::encode(&state).unwrap(), saved);
        io.canceled = false;
        put(&mut io, b"a/", b"same", b"A");
        put(&mut io, b"b/", b"same", b"B");
        close(&mut io, b"a/");
        close(&mut io, b"b/");
        let previous_io = io.clone();
        let previous_state = state.clone();
        assert!(unit(&mut io, &mut state).is_err());
        io = previous_io;
        state = previous_state;
        assert_eq!(io.work.len(), 2);
        assert_eq!(state.rows_written, 0);
        assert!(state.inputs.iter().all(|input| input.head.is_none()));
        assert!(io.output.is_empty());
    }
}
