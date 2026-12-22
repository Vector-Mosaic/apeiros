//! Describe the structure actually encountered. No schema of mathematical
//! concepts, conversion of arbitrary precision numbers to floats, or model
//! summary. Pointers are relative to the indicated JSON document.
use serde::de::{Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::value::RawValue;
use std::collections::{HashSet, VecDeque};
use std::fmt;

const MAX_TEXT: usize = 12 * 1024;
const MAX_NODES: usize = 1024;
const MAX_DEPTH: usize = 8;

// A small manifest is a witness to the part order and digest. Reject
// duplicate names (including nested and escaped equivalents) before
// serde_json::Value can silently replace an earlier declaration.
struct Unique;

impl<'de> Deserialize<'de> for Unique {
    fn deserialize<D: Deserializer<'de>>(input: D) -> Result<Self, D::Error> {
        input.deserialize_any(Self)
    }
}

impl<'de> Visitor<'de> for Unique {
    type Value = Self;
    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a JSON manifest with unique member names")
    }
    fn visit_map<A: MapAccess<'de>>(self, mut input: A) -> Result<Self, A::Error> {
        let mut keys = HashSet::new();
        while let Some(key) = input.next_key::<String>()? {
            if !keys.insert(key) {
                return Err(serde::de::Error::custom("duplicate manifest member"));
            }
            input.next_value::<Self>()?;
        }
        Ok(self)
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut input: A) -> Result<Self, A::Error> {
        while input.next_element::<Self>()?.is_some() {}
        Ok(self)
    }
    fn visit_bool<E>(self, _: bool) -> Result<Self, E> {
        Ok(self)
    }
    fn visit_str<E>(self, _: &str) -> Result<Self, E> {
        Ok(self)
    }
    fn visit_i64<E>(self, _: i64) -> Result<Self, E> {
        Ok(self)
    }
    fn visit_u64<E>(self, _: u64) -> Result<Self, E> {
        Ok(self)
    }
    fn visit_f64<E>(self, _: f64) -> Result<Self, E> {
        Ok(self)
    }
    fn visit_unit<E>(self) -> Result<Self, E> {
        Ok(self)
    }
}

pub(super) fn manifest(raw: &[u8]) -> Option<serde_json::Value> {
    serde_json::from_slice::<Unique>(raw).ok()?;
    serde_json::from_slice(raw).ok()
}

#[derive(Default)]
struct Children<'a> {
    count: usize,
    sample: Vec<(String, &'a RawValue)>,
}

struct Select;
impl<'de> Visitor<'de> for Select {
    type Value = Children<'de>;
    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a JSON container")
    }
    fn visit_map<A: MapAccess<'de>>(self, mut input: A) -> Result<Self::Value, A::Error> {
        let mut result = Children::default();
        // Keep the sample bounded even for large tables. Check each
        // displayed pointer against all later keys, including the tail.
        let mut displayed = HashSet::new();
        while let Some((key, value)) = input.next_entry::<String, &'de RawValue>()? {
            result.count += 1;
            if displayed.contains(&key) {
                return Err(serde::de::Error::custom("ambiguous sampled JSON pointer"));
            }
            if result.sample.len() < 64 && key.len() <= 160 && !key.chars().any(char::is_control) {
                result
                    .sample
                    .push((key.replace('~', "~0").replace('/', "~1"), value));
                displayed.insert(key);
            }
        }
        Ok(result)
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut input: A) -> Result<Self::Value, A::Error> {
        let mut result = Children::default();
        while let Some(value) = input.next_element::<&'de RawValue>()? {
            if result.count < 3 {
                result.sample.push((result.count.to_string(), value));
            }
            result.count += 1;
        }
        Ok(result)
    }
}

pub(super) struct Description {
    pub text: String,
    pub documents: usize,
}

pub(super) fn describe(body: &[u8]) -> Option<Description> {
    let text = std::str::from_utf8(body).ok()?;
    let mut stream = serde_json::Deserializer::from_str(text).into_iter::<&RawValue>();
    let mut queue = VecDeque::new();
    let mut documents = 0;
    // Complete syntax, including the unsampled tail. Multiple values must
    // be newline separated; a prefix followed by junk is not a table.
    while let Some(value) = stream.next() {
        let value = value.ok()?;
        if !value.get().starts_with(['{', '[']) {
            return None;
        }
        documents += 1;
        if documents <= 3 {
            queue.push_back((documents, String::new(), value, 0));
        }
        let rest = &text[stream.byte_offset()..];
        let separator = rest.len() - rest.trim_start_matches([' ', '\t', '\n', '\r']).len();
        if rest.len() > separator && !rest[..separator].contains('\n') {
            return None;
        }
    }
    if documents == 0 {
        return None;
    }
    let mut result = format!(
        "Structured JSON from a research capture ({documents} document(s)). Sampled paths and exact values. Paths use JSON Pointer within each document. Counts refer to the displayed containers only.\n"
    );
    let mut visited = 0;
    while let Some((doc, path, node, depth)) = queue.pop_front() {
        visited += 1;
        let value = node.get();
        let detail = if value.starts_with(['{', '[']) {
            let items = serde_json::Deserializer::from_str(value)
                .deserialize_any(Select)
                .ok()?;
            let kind = if value.starts_with('[') {
                "array entries"
            } else {
                "object members"
            };
            if depth < MAX_DEPTH {
                for (key, child) in items.sample {
                    if visited + queue.len() >= MAX_NODES {
                        break;
                    }
                    queue.push_back((doc, format!("{path}/{key}"), child, depth + 1));
                }
            }
            format!("{} {kind}", items.count)
        } else if value.len() <= 512 {
            value.to_string()
        } else {
            format!("{}-byte scalar omitted", value.len())
        };
        let line = format!("Document {doc} {path:?} = {detail}\n");
        if result.len() + line.len() > MAX_TEXT {
            break;
        }
        result.push_str(&line);
    }
    Some(Description {
        text: result,
        documents,
    })
}
