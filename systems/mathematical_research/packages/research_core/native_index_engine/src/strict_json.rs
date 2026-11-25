//! Closed input JSON decoding with duplicate decoded-key rejection.
//!
//! Container structure is built explicitly. Serde owns string/escape/Unicode
//! and primitive-token decoding, retaining its arbitrary_precision numbers.
//! Ordinary objects are never sent through serde's private number-marker path.
use serde_json::{Map, Value};

pub(crate) const MAX_DOCUMENT_BYTES: usize = 64 * 1024 * 1024;
const MAX_CONTAINER_DEPTH: usize = 128;

struct Parser<'a> {
    input: &'a [u8],
    offset: usize,
}

impl Parser<'_> {
    fn whitespace(&mut self) {
        while self.input.get(self.offset).is_some_and(|&byte| {
            matches!(byte, b' ' | b'\t' | b'\r' | b'\n')
        }) {
            self.offset += 1;
        }
    }

    fn take(&mut self, byte: u8) -> bool {
        if self.input.get(self.offset) == Some(&byte) {
            self.offset += 1;
            true
        } else {
            false
        }
    }

    fn string(&mut self) -> Result<String, String> {
        let start = self.offset;
        if !self.take(b'"') { return Err("JSON object key or string is absent".into()); }
        while let Some(&byte) = self.input.get(self.offset) {
            self.offset += 1;
            match byte {
                b'"' => {
                    return serde_json::from_slice::<String>(&self.input[start..self.offset])
                        .map_err(|_| "JSON string has invalid escaping or Unicode".into());
                }
                b'\\' => {
                    // Skip the escaped byte when locating the closing quote.
                    // Serde validates the escape itself, including \u pairs.
                    if self.offset == self.input.len() {
                        return Err("JSON string has a truncated escape".into());
                    }
                    self.offset += 1;
                }
                _ => {}
            }
        }
        Err("JSON string is unterminated".into())
    }

    fn primitive(&mut self) -> Result<Value, String> {
        let start = self.offset;
        while self.input.get(self.offset).is_some_and(|&byte| {
            !matches!(byte, b' ' | b'\t' | b'\r' | b'\n' | b',' | b']' | b'}')
        }) {
            self.offset += 1;
        }
        if self.offset == start { return Err("JSON value is absent".into()); }
        let parsed = serde_json::from_slice::<Value>(&self.input[start..self.offset])
            .map_err(|_| "JSON primitive token is invalid")?;
        match parsed {
            Value::Null | Value::Bool(_) | Value::Number(_) => Ok(parsed),
            _ => Err("JSON primitive token has an unexpected type".into()),
        }
    }

    fn array(&mut self, depth: usize) -> Result<Value, String> {
        self.offset += 1; // Opening '[' was selected by value().
        self.whitespace();
        let mut values = Vec::new();
        if self.take(b']') { return Ok(Value::Array(values)); }
        loop {
            values.push(self.value(depth)?);
            self.whitespace();
            if self.take(b']') { return Ok(Value::Array(values)); }
            if !self.take(b',') { return Err("JSON array separator is absent".into()); }
        }
    }

    fn object(&mut self, depth: usize) -> Result<Value, String> {
        self.offset += 1; // Opening '{' was selected by value().
        self.whitespace();
        let mut values = Map::new();
        if self.take(b'}') { return Ok(Value::Object(values)); }
        loop {
            self.whitespace();
            let key = self.string()?;
            // Compare decoded strings, so "a" and "\u0061" are duplicates.
            // Reject before inserting or interpreting the corresponding value.
            if values.contains_key(&key) { return Err("JSON object contains a duplicate key".into()); }
            self.whitespace();
            if !self.take(b':') { return Err("JSON object colon is absent".into()); }
            let entry = self.value(depth)?;
            values.insert(key, entry);
            self.whitespace();
            if self.take(b'}') { return Ok(Value::Object(values)); }
            if !self.take(b',') { return Err("JSON object separator is absent".into()); }
        }
    }

    fn value(&mut self, depth: usize) -> Result<Value, String> {
        self.whitespace();
        match self.input.get(self.offset).copied() {
            Some(b'[' | b'{') if depth >= MAX_CONTAINER_DEPTH => {
                Err("JSON container depth exceeds 128".into())
            }
            Some(b'[') => self.array(depth + 1),
            Some(b'{') => self.object(depth + 1),
            Some(b'"') => self.string().map(Value::String),
            Some(_) => self.primitive(),
            None => Err("JSON value is absent".into()),
        }
    }
}

pub fn value(input: &[u8]) -> Result<Value, String> {
    if input.len() > MAX_DOCUMENT_BYTES {
        return Err("JSON document exceeds 64 MiB".into());
    }
    let mut parser = Parser { input, offset: 0 };
    let value = parser.value(0)?;
    parser.whitespace();
    if parser.offset != input.len() { return Err("JSON document has trailing bytes".into()); }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::{MAX_CONTAINER_DEPTH, value};
    use serde_json::Value;

    #[test]
    fn rejects_duplicate_decoded_keys() {
        for bytes in [
            br#"{"a":1,"a":2}"#.as_slice(),
            br#"{"a":1,"\u0061":2}"#.as_slice(),
            br#"{"outer":[{"x":null,"\u0078":false}]}"#.as_slice(),
            br#"{"\uD834\uDD1E":1,"\ud834\udd1e":2}"#.as_slice(),
        ] {
            assert!(value(bytes).unwrap_err().contains("duplicate key"));
        }
    }

    #[test]
    fn preserves_arbitrary_precision_and_user_marker_objects() {
        let integer = "9".repeat(300);
        let input = format!(r#"{{"n":{integer},"fraction":1.234567890123456789,"negative":-{integer}}}"#);
        let parsed = value(input.as_bytes()).unwrap();
        assert_eq!(parsed["n"].as_number().unwrap().to_string(), integer);
        assert_eq!(parsed["negative"].as_number().unwrap().to_string(), format!("-{integer}"));
        assert_eq!(parsed["fraction"].as_number().unwrap().to_string(), "1.234567890123456789");
        let marker = value(br#"{"$serde_json::private::Number":"123"}"#).unwrap();
        assert!(marker.is_object());
        assert_eq!(marker["$serde_json::private::Number"], Value::String("123".into()));
    }

    #[test]
    fn preserves_unicode_scalars_and_distinct_normalizations() {
        let parsed = value(r#"{"𝄞":"\uD834\uDD1E","é":"e\u0301","nul":"\u0000"}"#.as_bytes()).unwrap();
        assert_eq!(parsed["𝄞"].as_str(), Some("𝄞"));
        assert_eq!(parsed["é"].as_str(), Some("e\u{301}"));
        assert_eq!(parsed["nul"].as_str(), Some("\0"));
        assert!(value(r#"{"é":1,"e\u0301":2}"#.as_bytes()).is_ok());
    }

    #[test]
    fn rejects_malformed_json_and_invalid_unicode() {
        for bytes in [
            b"".as_slice(), b"[1,]", b"{\"a\":1,}", b"{a:1}",
            b"{\"a\" 1}", b"[true false]", b"null false", b"01", b"+1",
            b"1e", b"NaN", b"[", b"{", b"\"unterminated", b"\"\\x\"",
            b"\"\\ud800\"", b"\"\\udc00\"", b"\"\xff\"", b"\"\n\"",
            b"[0]\0", b"\x0bnull",
        ] {
            assert!(value(bytes).is_err(), "malformed input was accepted");
        }
    }

    #[test]
    fn accepts_exact_depth_bound_and_rejects_the_next_container() {
        let allowed = format!("{}0{}", "[".repeat(MAX_CONTAINER_DEPTH), "]".repeat(MAX_CONTAINER_DEPTH));
        assert!(value(allowed.as_bytes()).is_ok());
        let denied = format!("[{allowed}]");
        assert!(value(denied.as_bytes()).unwrap_err().contains("depth exceeds"));
        let object = format!("{}0{}", "{\"x\":".repeat(MAX_CONTAINER_DEPTH), "}".repeat(MAX_CONTAINER_DEPTH));
        assert!(value(object.as_bytes()).is_ok());
        assert!(value(format!("[{object}]").as_bytes()).is_err());
    }

    #[test]
    fn accepts_json_whitespace_empty_containers_and_scalars() {
        for bytes in [
            b" \r\n\t{} \n".as_slice(), b"[]", b"[{},[]]", b"true",
            b"false", b"null", b"0", b"-0", b"1e9999", b"\"\"",
        ] {
            assert!(value(bytes).is_ok());
        }
    }
}
