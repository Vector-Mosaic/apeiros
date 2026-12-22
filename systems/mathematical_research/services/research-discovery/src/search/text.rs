//! Explicit lexical discovery. Ranking depends only on the query and each
//! immutable passage, never on live corpus statistics or a candidate cutoff.
use super::Selection;
use crate::sqlite::Cell;
use crate::{Engine, Error, Result, fold};
use serde_json::{Value, json};
use std::cmp::Reverse;
use std::collections::{BTreeMap, BinaryHeap, HashMap};

fn invalid(message: &str) -> Error {
    Error::new("invalid_request", message)
}

fn nonblank(value: &Value, field: &str) -> Result<String> {
    value
        .as_str()
        .filter(|v| !v.trim().is_empty() && !v.contains('\0'))
        .map(fold)
        .ok_or_else(|| invalid(&format!("{field} requires nonblank text without NUL")))
}

/// Whitespace separates clauses; double quotes group an exact phrase. Only
/// quote/backslash escapes are special, preserving mathematical backslashes.
fn clauses(query: &str) -> Result<Vec<String>> {
    if query.contains('\0') {
        return Err(invalid("Text query must not contain NUL"));
    }
    let mut chars = query.chars().peekable();
    let mut result = Vec::new();
    while chars.peek().is_some() {
        while chars.peek().is_some_and(|c| c.is_whitespace()) {
            chars.next();
        }
        if chars.peek().is_none() {
            break;
        }
        let quoted = chars.peek() == Some(&'"');
        if quoted {
            chars.next();
        }
        let mut body = String::new();
        let mut closed = !quoted;
        while let Some(c) = chars.next() {
            if c == '\\' && chars.peek().is_some_and(|v| matches!(v, '"' | '\\')) {
                body.push(chars.next().unwrap());
            } else if c == '"' {
                if !quoted {
                    return Err(invalid("A quoted phrase must begin at a clause boundary"));
                }
                closed = true;
                if chars.peek().is_some_and(|v| !v.is_whitespace()) {
                    return Err(invalid("A quoted phrase must end at a clause boundary"));
                }
                break;
            } else if !quoted && c.is_whitespace() {
                break;
            } else {
                body.push(c);
            }
        }
        if !closed {
            return Err(invalid("Unclosed quoted phrase in text query"));
        }
        if body.trim().is_empty() {
            return Err(invalid("Text query contains an empty phrase"));
        }
        let body = fold(&body);
        if !result.contains(&body) {
            result.push(body);
        }
    }
    if result.is_empty() {
        return Err(invalid(
            "Text query requires at least one term or quoted phrase",
        ));
    }
    Ok(result)
}

#[derive(Default)]
struct Bibliography {
    title: Option<String>,
    author: Option<String>,
    identifier: Option<String>,
    year_from: Option<i64>,
    year_to: Option<i64>,
}
impl Bibliography {
    fn parse(request: &Value) -> Result<Self> {
        let Some(value) = request.get("bibliography") else {
            return Ok(Self::default());
        };
        let values = value
            .as_object()
            .ok_or_else(|| invalid("bibliography must be an object"))?;
        if values.keys().any(|key| {
            !matches!(
                key.as_str(),
                "title" | "author" | "identifier" | "year_from" | "year_to"
            )
        }) {
            return Err(invalid("Unknown bibliography filter"));
        }
        let string = |name| values.get(name).map(|v| nonblank(v, name)).transpose();
        let year = |name| {
            values
                .get(name)
                .map(|v| {
                    v.as_i64()
                        .filter(|n| (1..=9999).contains(n))
                        .ok_or_else(|| {
                            invalid("Bibliographic years must be integers from 1 through 9999")
                        })
                })
                .transpose()
        };
        let result = Self {
            title: string("title")?,
            author: string("author")?,
            identifier: string("identifier")?,
            year_from: year("year_from")?,
            year_to: year("year_to")?,
        };
        if result
            .year_from
            .zip(result.year_to)
            .is_some_and(|(a, b)| a > b)
        {
            return Err(invalid("year_from must not exceed year_to"));
        }
        Ok(result)
    }
    fn active(&self) -> bool {
        self.title.is_some()
            || self.author.is_some()
            || self.identifier.is_some()
            || self.year_from.is_some()
            || self.year_to.is_some()
    }
    fn matches(&self, source: &Value) -> bool {
        let contains = |value: Option<&Value>, query: &str| -> bool {
            value.is_some_and(|v| match v {
                Value::String(s) => fold(s).contains(query),
                Value::Array(items) => items
                    .iter()
                    .filter_map(Value::as_str)
                    .any(|s| fold(s).contains(query)),
                _ => false,
            })
        };
        if self
            .title
            .as_ref()
            .is_some_and(|q| !contains(source.get("title"), q))
        {
            return false;
        }
        if self.author.as_ref().is_some_and(|q| {
            !["/metadata/authors", "/metadata/publication/authors"]
                .iter()
                .any(|path| contains(source.pointer(path), q))
        }) {
            return false;
        }
        if self.identifier.as_ref().is_some_and(|q| {
            ![
                "/source_id",
                "/work_id",
                "/metadata/doi",
                "/metadata/pdf_isbn",
                "/metadata/isbn",
                "/metadata/arxiv_id",
                "/metadata/publication/doi",
                "/metadata/publication/paper_id",
            ]
            .iter()
            .any(|path| contains(source.pointer(path), q))
        }) {
            return false;
        }
        if self.year_from.is_some() || self.year_to.is_some() {
            // Only explicitly recorded year fields qualify. A source identifier,
            // dataset revision or last-updated timestamp is not publication year.
            let year = [
                "/metadata/publication_year",
                "/metadata/year",
                "/metadata/publication/publication_year",
                "/metadata/publication/year",
            ]
            .iter()
            .find_map(|path| {
                source
                    .pointer(path)
                    .and_then(|v| {
                        v.as_i64().or_else(|| {
                            v.as_str()
                                .filter(|s| s.len() == 4 && s.bytes().all(|c| c.is_ascii_digit()))
                                .and_then(|s| s.parse().ok())
                        })
                    })
                    .filter(|n| (1..=9999).contains(n))
            });
            let Some(year) = year else {
                return false;
            };
            if self.year_from.is_some_and(|v| year < v) || self.year_to.is_some_and(|v| year > v) {
                return false;
            }
        }
        true
    }
}

struct Query {
    clauses: Vec<String>,
    all: bool,
    exclude: Vec<String>,
    bibliography: Bibliography,
}
impl Query {
    fn new(request: &Value, query: &str) -> Result<Self> {
        let all = match request.get("text_mode") {
            None => true,
            Some(v) if v == "all" => true,
            Some(v) if v == "any" => false,
            _ => return Err(invalid("text_mode must be all or any")),
        };
        let exclude = match request.get("exclude") {
            None => Vec::new(),
            Some(v) => v
                .as_array()
                .ok_or_else(|| invalid("exclude must be an array of literal phrases"))?
                .iter()
                .map(|v| nonblank(v, "exclude"))
                .collect::<Result<Vec<_>>>()?,
        };
        Ok(Self {
            clauses: clauses(query)?,
            all,
            exclude,
            bibliography: Bibliography::parse(request)?,
        })
    }
    fn fts(&self) -> Option<String> {
        let long = self
            .clauses
            .iter()
            .filter(|q| q.chars().count() >= 3)
            .collect::<Vec<_>>();
        // In any mode a short clause could match without any indexed long
        // clause; omitting it would silently make recall incomplete.
        if long.is_empty() || (!self.all && long.len() != self.clauses.len()) {
            return None;
        }
        Some(
            long.iter()
                .map(|q| format!("\"{}\"", q.replace('"', "\"\"")))
                .collect::<Vec<_>>()
                .join(if self.all { " AND " } else { " OR " }),
        )
    }
    fn score(&self, body: &str, id: i64) -> Option<Rank> {
        if self.exclude.iter().any(|q| body.contains(q)) {
            return None;
        }
        // All occurrences of one folded clause have the same byte span.
        // Its first occurrence therefore wins every proximity tie.
        if let [query] = self.clauses.as_slice() {
            return Some(Rank {
                matched: Reverse(1),
                span: query.len(),
                start: body.find(query)?,
                id,
            });
        }
        let mut occurrences = Vec::new();
        let mut matched = 0;
        for (clause, query) in self.clauses.iter().enumerate() {
            let mut from = 0;
            let before = occurrences.len();
            while let Some(offset) = body[from..].find(query) {
                let start = from + offset;
                occurrences.push((start, start + query.len(), clause));
                // Include overlapping occurrences and preserve UTF-8 boundaries.
                from = start + body[start..].chars().next().unwrap().len_utf8();
            }
            if occurrences.len() > before {
                matched += 1;
            } else if self.all {
                return None;
            }
        }
        if matched == 0 {
            return None;
        }
        occurrences.sort_unstable();
        let mut counts = vec![0usize; self.clauses.len()];
        let mut ends = BTreeMap::<usize, usize>::new();
        let (mut covered, mut left) = (0, 0);
        let mut best = (usize::MAX, usize::MAX);
        for &(_, end, clause) in &occurrences {
            if counts[clause] == 0 {
                covered += 1;
            }
            counts[clause] += 1;
            *ends.entry(end).or_default() += 1;
            while covered == matched {
                let (start, old_end, old_clause) = occurrences[left];
                let last_end = *ends.last_key_value().unwrap().0;
                best = best.min((last_end - start, start));
                counts[old_clause] -= 1;
                if counts[old_clause] == 0 {
                    covered -= 1;
                }
                let count = ends.get_mut(&old_end).unwrap();
                *count -= 1;
                if *count == 0 {
                    ends.remove(&old_end);
                }
                left += 1;
            }
        }
        Some(Rank {
            matched: Reverse(matched),
            span: best.0,
            start: best.1,
            id,
        })
    }
}

#[derive(Eq, PartialEq, Ord, PartialOrd)]
struct Rank {
    matched: Reverse<usize>,
    span: usize,
    start: usize,
    id: i64,
}

pub(super) struct TextResult {
    pub ranked: Vec<(i64, Value)>,
    pub more: bool,
    pub matched: usize,
    pub scope: Value,
}

impl Engine {
    pub(super) fn text_candidates(
        &self,
        selection: &Selection,
        request: &Value,
        raw: &str,
        on_ready: impl FnOnce() -> Result<()>,
    ) -> Result<TextResult> {
        let query = Query::new(request, raw)?;
        on_ready()?;
        let excluded = crate::source_fidelity::excluded_passage_ids(&self.db, selection.snapshot)?;
        let fts = query.fts();
        let (sql, args) = match &fts {
            Some(value) => (
                "SELECT p.id,p.record_id FROM literal_index JOIN passages p ON p.id=literal_index.rowid WHERE literal_index MATCH ?",
                vec![Cell::Text(value.clone())],
            ),
            None => ("SELECT id,record_id FROM passages", Vec::new()),
        };
        let mut rows = self.db.prepare(sql, &args)?;
        // Both statements live only for this scan. The changing lookup key
        // comes first, followed by the fixed snapshot and selection bindings.
        let bibliography = query.bibliography.active();
        let column = if bibliography { "s.manifest" } else { "1" };
        let mut scope_args = vec![Cell::Null];
        scope_args.extend(selection.args.iter().cloned());
        let mut eligible = self.db.prepare(
            &format!(
                "SELECT {column} FROM sources s WHERE s.record_id=? AND {}",
                selection.predicate
            ),
            &scope_args,
        )?;
        let mut folded = self
            .db
            .prepare("SELECT folded FROM passages WHERE id=?", &[])?;
        let mut sources = HashMap::<String, bool>::new();
        let mut heap = BinaryHeap::new();
        let extent = selection
            .offset
            .checked_add(selection.limit)
            .and_then(|v| v.checked_add(1))
            .ok_or_else(|| invalid("Text result page extent overflows"))?;
        let mut matched = 0usize;
        while let Some(row) = rows.next()? {
            let id = row[0].integer()?;
            if excluded.contains(&id) {
                continue;
            }
            let record = row[1].text()?;
            let allowed = if let Some(allowed) = sources.get(record) {
                *allowed
            } else {
                // Eligibility and metadata are source facts: inspect once per
                // actually matched source, not for every passage or all sources.
                let allowed = match eligible.lookup(&row[1])? {
                    None => false,
                    Some(_) if !bibliography => true,
                    Some(row) => query
                        .bibliography
                        .matches(&serde_json::from_str::<Value>(row[0].text()?)?),
                };
                sources.insert(record.to_owned(), allowed);
                allowed
            };
            if !allowed {
                continue;
            }
            let body = folded
                .lookup(&row[0])?
                .ok_or_else(|| Error::new("index_corrupt", "Selected text passage disappeared"))?;
            let Some(rank) = query.score(body[0].text()?, id) else {
                continue;
            };
            matched += 1;
            // Keep only the requested sorted prefix, while examining every
            // match. This limits retained sorting memory, never search recall.
            if heap.len() < extent {
                heap.push(rank);
            } else if heap.peek().is_some_and(|worst| &rank < worst) {
                heap.pop();
                heap.push(rank);
            }
        }
        let more = matched > selection.offset.saturating_add(selection.limit);
        let ranked = heap.into_sorted_vec().into_iter().skip(selection.offset).take(selection.limit).enumerate()
            .map(|(i, rank)| (rank.id, json!([{"channel":"text","rank":selection.offset+i+1,
                "matched_clauses":rank.matched.0,"total_clauses":query.clauses.len(),
                "minimum_covering_span_folded_utf8_bytes":rank.span,"first_covering_span_folded_utf8_offset":rank.start,
                "meaning":"literal clause coverage and proximity; not mathematical equivalence"}]))).collect();
        Ok(TextResult {
            ranked,
            more,
            matched,
            scope: json!({
                "procedure":"exhaustive_lexical_clauses_v1", "text_mode":if query.all{"all"}else{"any"},
                "clauses":query.clauses, "exclude":query.exclude,
                "matching":"Unicode casefolded literal substrings; quoted phrases preserve internal whitespace; no stemming or inferred equivalence",
                "ranking":["matched_distinct_clauses_descending","minimum_covering_span_folded_utf8_bytes_ascending","first_covering_span_folded_utf8_offset_ascending","immutable_passage_id_ascending"],
                "index":if fts.is_some(){"fts5_trigram_candidates_verified_as_substrings"}else{"selected_text_scan_required_by_short_clauses"},
                "candidate_limit":Value::Null,"matched_passages":matched,
                "bibliography":request.get("bibliography").cloned().unwrap_or(json!({})),
                "bibliographic_year":"explicit recorded year fields only; unknown years do not match a year filter",
                "exhaustion_meaning":"all literal matches in the selected index snapshot and source scope, not absence of relevant mathematics"
            }),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explicit_clause_parser_preserves_math_and_rejects_ambiguous_quotes() {
        assert_eq!(
            clauses("positive \"unique measure\" \\alpha STRASSE Straße").unwrap(),
            vec!["positive", "unique measure", "\\alpha", "strasse"]
        );
        assert_eq!(clauses(r#""quote \"x\"""#).unwrap(), vec!["quote \"x\""]);
        for input in [" ", "\"\"", "\"unfinished", "x\"y", "\"x\"y", "a\0b"] {
            assert!(clauses(input).is_err(), "{input:?}");
        }
    }

    #[test]
    fn shortest_span_handles_overlap_and_variable_phrase_lengths() {
        let q = Query::new(&json!({"text_mode":"any"}), "\"alpha beta\" beta gamma").unwrap();
        let score = q
            .score("alpha beta x x gamma; alpha beta gamma", 1)
            .unwrap();
        assert_eq!(score.matched.0, 3);
        assert_eq!(score.span, "alpha beta gamma".len());
        assert_eq!(score.start, "alpha beta x x gamma; ".len());
        let q = Query::new(&json!({}), "aaa aaaa").unwrap();
        assert_eq!(q.score("aaaa", 1).unwrap().span, 4);
    }
}
