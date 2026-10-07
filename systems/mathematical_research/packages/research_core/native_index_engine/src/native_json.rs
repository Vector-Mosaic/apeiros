//! Bounded, restartable validation of a physical Capture descriptor reference.
//!
//! Core owns canonical JSON production and scientific authorization. This scanner
//! authenticates all supplied bytes, JSON syntax/UTF-8 and native index selectors;
//! it never reconstructs the descriptor. Canonical key order and nonselector-key
//! uniqueness remain Core's canonicalization responsibility. Checkpoints/receipts
//! must be held in the caller's authenticated build state, not accepted as proof
//! from an arbitrary request. Commit each returned checkpoint with its work unit.
use crate::native_blocks::{BlockIo, CHUNK_BYTES, JsonValueRef};
use crate::sql::Result;
use serde::{Deserialize, Serialize};
use serde_json::Value;

const PROFILE: &str = "rhx-capture-json-scan-v1";
// Existing serde_json's default 128 counter rejects on reaching zero: at most
// 127 simultaneously open containers. There are no new text/array/integer caps.
const MAX_DEPTH: usize = 127;
const SELECTORS: [&str; 3] = ["id", "origin_epoch_id", "capture_kind"];

fn fail(message: &str) -> String {
    format!("native Capture descriptor: {message}")
}
fn digest_value<T: Serialize>(value: &T) -> Result<String> {
    Ok(crate::model::digest(
        &serde_json::to_vec(value).map_err(|_| fail("binding cannot be serialized"))?,
    ))
}
fn expected(selectors: &Value) -> Result<[&Value; 3]> {
    let object = selectors
        .as_object()
        .ok_or_else(|| fail("selector object is absent"))?;
    if object.len() != 3
        || SELECTORS.iter().any(|name| !object.contains_key(*name))
        || !object["id"].is_string()
        || !(object["origin_epoch_id"].is_string() || object["origin_epoch_id"].is_null())
        || !matches!(
            object["capture_kind"].as_str(),
            Some("assignment" | "output")
        )
    {
        return Err(fail("selector object shape differs"));
    }
    Ok([
        &object["id"],
        &object["origin_epoch_id"],
        &object["capture_kind"],
    ])
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct CaptureCheckpoint {
    profile: String,
    descriptor_sha256: String,
    selectors_sha256: String,
    pub offset: u64,
    hash_state: Option<Vec<u8>>,
    parser: Parser,
    completed: bool,
}
impl std::fmt::Debug for CaptureCheckpoint {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        // Hash checkpoints can contain source bytes: never include them in logs.
        f.debug_struct("CaptureCheckpoint")
            .field("offset", &self.offset)
            .field("completed", &self.completed)
            .finish()
    }
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct CaptureReceipt {
    pub profile: String,
    pub descriptor: JsonValueRef,
    pub selectors_sha256: String,
}
impl CaptureReceipt {
    /// Checks exact reuse binding, not provenance of an arbitrary supplied receipt.
    pub fn check(&self, descriptor: &JsonValueRef, selectors: &Value) -> Result<()> {
        expected(selectors)?;
        descriptor.check()?;
        if self.profile != PROFILE
            || digest_value(&self.descriptor)? != digest_value(descriptor)?
            || self.selectors_sha256 != digest_value(selectors)?
        {
            return Err(fail("completion receipt binding differs"));
        }
        Ok(())
    }
}
pub(crate) struct CaptureStep {
    pub checkpoint: CaptureCheckpoint,
    pub receipt: Option<CaptureReceipt>,
}

/// Performs at most `budget` content bytes; parser/hash state survives a boundary
/// inside any token, UTF-8 scalar, Unicode escape, nested value or giant number.
/// The supplied previous checkpoint is untouched on error. This reads only the
/// immutable referenced chunks and writes no database state itself.
pub(crate) fn validate_capture_step<I: BlockIo + ?Sized>(
    io: &mut I,
    descriptor: &JsonValueRef,
    selectors: &Value,
    previous: Option<&CaptureCheckpoint>,
    budget: usize,
) -> Result<CaptureStep> {
    descriptor.check()?;
    let values = expected(selectors)?;
    if budget == 0 || budget > CHUNK_BYTES {
        return Err(fail("scan budget differs"));
    }
    let descriptor_sha256 = digest_value(descriptor)?;
    let selectors_sha256 = digest_value(selectors)?;
    let mut state = previous.cloned().unwrap_or_else(|| CaptureCheckpoint {
        profile: PROFILE.into(),
        descriptor_sha256: descriptor_sha256.clone(),
        selectors_sha256: selectors_sha256.clone(),
        offset: 0,
        hash_state: None,
        parser: Parser::default(),
        completed: false,
    });
    if state.profile != PROFILE
        || state.descriptor_sha256 != descriptor_sha256
        || state.selectors_sha256 != selectors_sha256
        || state.offset > descriptor.utf8_bytes
        || (state.offset == 0) != state.hash_state.is_none()
        || (state.completed && state.offset != descriptor.utf8_bytes)
    {
        return Err(fail("checkpoint binding or offset differs"));
    }
    state.parser.check()?;
    // The hash owner validates its closed serialized state envelope first. The
    // version-bound RHXSHA01 header carries its authenticated-storage byte count.
    crate::resumable_hash::step(state.hash_state.as_deref(), &[], false)
        .map_err(|e| e.to_string())?;
    if let Some(hash) = &state.hash_state {
        if hash.get(..8) != Some(b"RHXSHA01".as_slice())
            || hash
                .get(16..24)
                .and_then(|bytes| bytes.try_into().ok())
                .map(u64::from_be_bytes)
                != Some(state.offset)
        {
            return Err(fail("hash and parser offsets differ"));
        }
    }
    if !state.completed {
        let take = (descriptor.utf8_bytes - state.offset).min(budget as u64) as usize;
        if take > 0 {
            let bytes = descriptor.read(io, state.offset, take)?;
            if bytes.len() != take {
                return Err(fail("chunk coverage differs"));
            }
            state.parser.feed(&bytes, values)?;
            let hashed = crate::resumable_hash::step(state.hash_state.as_deref(), &bytes, false)
                .map_err(|e| e.to_string())?;
            state.hash_state = Some(hashed.state);
            state.offset += bytes.len() as u64;
        }
    }
    if state.offset == descriptor.utf8_bytes {
        state.parser.finish()?;
        let hashed = crate::resumable_hash::step(state.hash_state.as_deref(), &[], true)
            .map_err(|e| e.to_string())?;
        let bytes = hashed
            .digest
            .ok_or_else(|| fail("final content digest absent"))?;
        let actual = bytes
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect::<String>();
        if actual != descriptor.sha256 {
            return Err(fail("content digest differs"));
        }
        state.completed = true;
    }
    let receipt = state.completed.then(|| CaptureReceipt {
        profile: PROFILE.into(),
        descriptor: descriptor.clone(),
        selectors_sha256,
    });
    Ok(CaptureStep {
        checkpoint: state,
        receipt,
    })
}

/// Convenience for small legacy fixtures. Production large-source admission uses
/// validate_capture_step and stores each returned checkpoint, never this loop.
pub(crate) fn validate_capture<I: BlockIo + ?Sized>(
    io: &mut I,
    descriptor: &JsonValueRef,
    selectors: &Value,
) -> Result<()> {
    let mut previous = None;
    loop {
        let step =
            validate_capture_step(io, descriptor, selectors, previous.as_ref(), CHUNK_BYTES)?;
        if step.receipt.is_some() {
            return Ok(());
        }
        previous = Some(step.checkpoint);
    }
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
enum Frame {
    ObjectFirst,
    ObjectKey,
    ObjectColon,
    ObjectValue,
    ObjectAfter,
    ArrayFirst,
    ArrayValue,
    ArrayAfter,
}
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Parser {
    stack: Vec<Frame>,
    started: bool,
    done: bool,
    seen: [bool; 3],
    selector: Option<u8>,
    token: Token,
}
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
enum Token {
    #[default]
    Idle,
    String(StringToken),
    Number(NumberToken),
    Literal(LiteralToken),
}
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
enum Role {
    Key { root: bool },
    Value { selector: Option<u8> },
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct StringToken {
    role: Role,
    offset: u64,
    candidates: [bool; 3],
    mode: StringMode,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
enum StringMode {
    Normal,
    Escape,
    Unicode {
        value: u16,
        digits: u8,
        high: Option<u16>,
    },
    LowSlash {
        high: u16,
    },
    LowU {
        high: u16,
    },
    Utf8 {
        bytes: Vec<u8>,
        width: u8,
    },
}
impl StringToken {
    fn new(role: Role) -> Self {
        Self {
            role,
            offset: 0,
            candidates: [true; 3],
            mode: StringMode::Normal,
        }
    }
    fn scalar(&mut self, scalar: char, expected: [&Value; 3]) -> Result<()> {
        let mut bytes = [0; 4];
        let text = scalar.encode_utf8(&mut bytes).as_bytes();
        match self.role {
            Role::Key { root: true } => {
                for (candidate, name) in self.candidates.iter_mut().zip(SELECTORS) {
                    *candidate &= usize::try_from(self.offset).ok().and_then(|offset| {
                        name.as_bytes()
                            .get(offset..offset.saturating_add(text.len()))
                    }) == Some(text);
                }
            }
            Role::Value {
                selector: Some(index),
            } => {
                let expected = expected
                    .get(index as usize)
                    .and_then(|value| value.as_str())
                    .ok_or_else(|| fail("selector string type differs"))?;
                if usize::try_from(self.offset).ok().and_then(|offset| {
                    expected
                        .as_bytes()
                        .get(offset..offset.saturating_add(text.len()))
                }) != Some(text)
                {
                    return Err(fail("selector value differs"));
                }
            }
            _ => {}
        }
        self.offset = self
            .offset
            .checked_add(text.len() as u64)
            .ok_or_else(|| fail("string offset overflow"))?;
        Ok(())
    }
    fn byte(&mut self, byte: u8, expected: [&Value; 3]) -> Result<bool> {
        let mode = std::mem::replace(&mut self.mode, StringMode::Normal);
        let mut scalar = None;
        match mode {
            StringMode::Normal => match byte {
                b'"' => {
                    if let Role::Value {
                        selector: Some(index),
                    } = self.role
                    {
                        if expected
                            .get(index as usize)
                            .and_then(|value| value.as_str())
                            .map(str::len)
                            != usize::try_from(self.offset).ok()
                        {
                            return Err(fail("selector string length differs"));
                        }
                    }
                    return Ok(true);
                }
                b'\\' => self.mode = StringMode::Escape,
                0..=0x1f => return Err(fail("unescaped control in string")),
                0x20..=0x7f => scalar = Some(byte as char),
                _ => {
                    let width = match byte {
                        0xc2..=0xdf => 2,
                        0xe0..=0xef => 3,
                        0xf0..=0xf4 => 4,
                        _ => return Err(fail("invalid UTF-8 lead byte")),
                    };
                    self.mode = StringMode::Utf8 {
                        bytes: vec![byte],
                        width,
                    };
                }
            },
            StringMode::Escape => {
                scalar = match byte {
                    b'"' => Some('"'),
                    b'\\' => Some('\\'),
                    b'/' => Some('/'),
                    b'b' => Some('\u{8}'),
                    b'f' => Some('\u{c}'),
                    b'n' => Some('\n'),
                    b'r' => Some('\r'),
                    b't' => Some('\t'),
                    b'u' => {
                        self.mode = StringMode::Unicode {
                            value: 0,
                            digits: 0,
                            high: None,
                        };
                        None
                    }
                    _ => return Err(fail("invalid string escape")),
                }
            }
            StringMode::Unicode {
                value,
                digits,
                high,
            } => {
                let digit = match byte {
                    b'0'..=b'9' => byte - b'0',
                    b'a'..=b'f' => byte - b'a' + 10,
                    b'A'..=b'F' => byte - b'A' + 10,
                    _ => return Err(fail("invalid Unicode escape")),
                };
                let value = value
                    .checked_mul(16)
                    .and_then(|v| v.checked_add(u16::from(digit)))
                    .ok_or_else(|| fail("Unicode escape overflow"))?;
                if digits < 3 {
                    self.mode = StringMode::Unicode {
                        value,
                        digits: digits + 1,
                        high,
                    };
                } else if let Some(high) = high {
                    if !(0xdc00..=0xdfff).contains(&value) {
                        return Err(fail("invalid Unicode surrogate pair"));
                    }
                    scalar = Some(
                        char::from_u32(
                            0x10000 + ((u32::from(high) - 0xd800) << 10) + u32::from(value)
                                - 0xdc00,
                        )
                        .ok_or_else(|| fail("invalid Unicode scalar"))?,
                    );
                } else if (0xd800..=0xdbff).contains(&value) {
                    self.mode = StringMode::LowSlash { high: value };
                } else {
                    scalar = Some(
                        char::from_u32(u32::from(value))
                            .ok_or_else(|| fail("invalid Unicode scalar"))?,
                    );
                }
            }
            StringMode::LowSlash { high } => {
                if byte != b'\\' {
                    return Err(fail("Unicode low surrogate absent"));
                }
                self.mode = StringMode::LowU { high };
            }
            StringMode::LowU { high } => {
                if byte != b'u' {
                    return Err(fail("Unicode low surrogate absent"));
                }
                self.mode = StringMode::Unicode {
                    value: 0,
                    digits: 0,
                    high: Some(high),
                };
            }
            StringMode::Utf8 { mut bytes, width } => {
                bytes.push(byte);
                if bytes.len() < width as usize {
                    self.mode = StringMode::Utf8 { bytes, width };
                } else {
                    scalar = Some(
                        std::str::from_utf8(&bytes)
                            .map_err(|_| fail("invalid UTF-8 scalar"))?
                            .chars()
                            .next()
                            .ok_or_else(|| fail("empty UTF-8 scalar"))?,
                    );
                }
            }
        }
        if let Some(scalar) = scalar {
            self.scalar(scalar, expected)?;
        }
        Ok(false)
    }
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
enum Literal {
    Null,
    True,
    False,
}
impl Literal {
    fn bytes(self) -> &'static [u8] {
        match self {
            Self::Null => b"null",
            Self::True => b"true",
            Self::False => b"false",
        }
    }
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct LiteralToken {
    literal: Literal,
    offset: u8,
}

// Exact round-to-nearest binary64 overflow midpoint: 2^1024 - 2^970. Retain at
// most 309 significant digits, not a giant token. Arbitrary integer precision is
// unchanged; subnormal underflow including zero is finite.
const FLOAT_OVERFLOW: &[u8;309] = b"179769313486231580793728971405303415079934132710037826936173778980444968292764750946649017977587207096330286416692887910946555547851940402630657488671505820681908902000708383676273854845817711531764475730270069855571366959622842914819860834936475292719074168444365510704342711559699508093042880177904174497792";
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Magnitude {
    digits: u64,
    whole: u64,
    first: Option<u64>,
    prefix: Vec<u8>,
}
impl Magnitude {
    fn new() -> Self {
        Self {
            digits: 0,
            whole: 0,
            first: None,
            prefix: Vec::new(),
        }
    }
    fn digit(&mut self, digit: u8, whole: bool) -> Result<()> {
        if self.first.is_none() && digit != b'0' {
            self.first = Some(self.digits);
        }
        if self.first.is_some() && self.prefix.len() < 309 {
            self.prefix.push(digit);
        }
        self.digits = self
            .digits
            .checked_add(1)
            .ok_or_else(|| fail("number length overflow"))?;
        if whole {
            self.whole = self
                .whole
                .checked_add(1)
                .ok_or_else(|| fail("number length overflow"))?;
        }
        Ok(())
    }
    fn finite(&self, exponent: i128) -> bool {
        let Some(first) = self.first else {
            return true;
        };
        let order = exponent
            .saturating_add(i128::from(self.whole))
            .saturating_sub(i128::from(first) + 1);
        if order != 308 {
            return order < 308;
        }
        self.prefix
            .iter()
            .copied()
            .chain(std::iter::repeat(b'0'))
            .take(309)
            .cmp(FLOAT_OVERFLOW.iter().copied())
            .is_lt()
    }
}
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
enum NumberStage {
    Sign,
    Zero,
    Integer,
    Dot,
    Fraction,
    Exponent,
    ExponentSign,
    ExponentDigits,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct NumberToken {
    stage: NumberStage,
    magnitude: Magnitude,
    floating: bool,
    exponent: i128,
    negative: bool,
}
impl NumberToken {
    fn new() -> Self {
        Self {
            stage: NumberStage::Sign,
            magnitude: Magnitude::new(),
            floating: false,
            exponent: 0,
            negative: false,
        }
    }
    fn byte(&mut self, byte: u8) -> Result<bool> {
        match self.stage {
            NumberStage::Sign => match byte {
                b'0' => {
                    self.magnitude.digit(byte, true)?;
                    self.stage = NumberStage::Zero;
                }
                b'1'..=b'9' => {
                    self.magnitude.digit(byte, true)?;
                    self.stage = NumberStage::Integer;
                }
                _ => return Err(fail("number requires an integer part")),
            },
            NumberStage::Zero | NumberStage::Integer => match byte {
                b'0'..=b'9' if matches!(self.stage, NumberStage::Integer) => {
                    self.magnitude.digit(byte, true)?
                }
                b'.' => {
                    self.floating = true;
                    self.stage = NumberStage::Dot;
                }
                b'e' | b'E' => {
                    self.floating = true;
                    self.stage = NumberStage::Exponent;
                }
                _ => {
                    self.finish()?;
                    return Ok(false);
                }
            },
            NumberStage::Dot => {
                if !byte.is_ascii_digit() {
                    return Err(fail("fraction requires digits"));
                }
                self.magnitude.digit(byte, false)?;
                self.stage = NumberStage::Fraction;
            }
            NumberStage::Fraction => match byte {
                b'0'..=b'9' => self.magnitude.digit(byte, false)?,
                b'e' | b'E' => self.stage = NumberStage::Exponent,
                _ => {
                    self.finish()?;
                    return Ok(false);
                }
            },
            NumberStage::Exponent => match byte {
                b'-' | b'+' => {
                    self.negative = byte == b'-';
                    self.stage = NumberStage::ExponentSign;
                }
                b'0'..=b'9' => {
                    self.exponent = i128::from(byte - b'0');
                    self.stage = NumberStage::ExponentDigits;
                }
                _ => return Err(fail("exponent requires digits")),
            },
            NumberStage::ExponentSign => {
                if !byte.is_ascii_digit() {
                    return Err(fail("exponent requires digits"));
                }
                self.exponent = i128::from(byte - b'0');
                self.stage = NumberStage::ExponentDigits;
            }
            NumberStage::ExponentDigits => match byte {
                b'0'..=b'9' => {
                    self.exponent = self
                        .exponent
                        .saturating_mul(10)
                        .saturating_add(i128::from(byte - b'0'))
                }
                _ => {
                    self.finish()?;
                    return Ok(false);
                }
            },
        }
        Ok(true)
    }
    fn finish(&self) -> Result<()> {
        if !matches!(
            self.stage,
            NumberStage::Zero
                | NumberStage::Integer
                | NumberStage::Fraction
                | NumberStage::ExponentDigits
        ) {
            return Err(fail("incomplete number"));
        }
        if self.floating
            && !self.magnitude.finite(if self.negative {
                -self.exponent
            } else {
                self.exponent
            })
        {
            return Err(fail("nonfinite JSON float"));
        }
        Ok(())
    }
}

impl Parser {
    fn check(&self) -> Result<()> {
        if self.stack.len() > MAX_DEPTH
            || (self.done && (!self.stack.is_empty() || !self.started))
            || self.selector.is_some_and(|index| index >= 3)
            || (!self.started
                && (!self.stack.is_empty() || self.done || self.seen.iter().any(|v| *v)))
        {
            return Err(fail("parser checkpoint shape differs"));
        }
        match &self.token {
            Token::String(token) => {
                if matches!(token.role,Role::Value {selector:Some(index)} if index>=3) {
                    return Err(fail("string selector checkpoint differs"));
                }
                match &token.mode {
                    StringMode::Unicode {
                        value,
                        digits,
                        high,
                    } => {
                        if *digits > 3
                            || (*digits == 0 && *value != 0)
                            || (*digits > 0 && u32::from(*value) >= (1u32 << (*digits as u32 * 4)))
                            || high.is_some_and(|v| !(0xd800..=0xdbff).contains(&v))
                        {
                            return Err(fail("Unicode checkpoint differs"));
                        }
                    }
                    StringMode::LowSlash { high } | StringMode::LowU { high }
                        if !(0xd800..=0xdbff).contains(high) =>
                    {
                        return Err(fail("surrogate checkpoint differs"));
                    }
                    StringMode::Utf8 { bytes, width }
                        if !(2..=4).contains(width)
                            || bytes.is_empty()
                            || bytes.len() >= *width as usize =>
                    {
                        return Err(fail("UTF-8 checkpoint differs"));
                    }
                    _ => {}
                }
            }
            Token::Number(token) => {
                let m = &token.magnitude;
                if token.exponent < 0
                    || m.prefix.len() > 309
                    || m.prefix.iter().any(|b| !b.is_ascii_digit())
                    || m.whole > m.digits
                    || m.first.is_some_and(|first| first >= m.digits)
                    || (m.first.is_none() != m.prefix.is_empty())
                {
                    return Err(fail("number checkpoint differs"));
                }
            }
            Token::Literal(token)
                if token.offset == 0 || token.offset as usize >= token.literal.bytes().len() =>
            {
                return Err(fail("literal checkpoint differs"));
            }
            _ => {}
        }
        Ok(())
    }
    fn push(&mut self, frame: Frame) -> Result<()> {
        if self.stack.len() >= MAX_DEPTH {
            return Err(fail("native JSON nesting envelope exceeded"));
        }
        self.stack.push(frame);
        Ok(())
    }
    fn close(&mut self) {
        self.stack.pop();
        if self.stack.is_empty() {
            self.done = true;
        }
    }
    fn begin_value(&mut self, byte: u8, values: [&Value; 3]) -> Result<()> {
        let selector = if self.stack.len() == 1 {
            self.selector.take()
        } else {
            None
        };
        if let Some(index) = selector {
            let expected = values
                .get(index as usize)
                .ok_or_else(|| fail("selector index differs"))?;
            if !((expected.is_null() && byte == b'n') || (expected.is_string() && byte == b'"')) {
                return Err(fail("selector type differs"));
            }
            if self.seen[index as usize] {
                return Err(fail("duplicate Capture selector"));
            }
            self.seen[index as usize] = true;
        }
        match byte {
            b'{' => self.push(Frame::ObjectFirst)?,
            b'[' => self.push(Frame::ArrayFirst)?,
            b'"' => self.token = Token::String(StringToken::new(Role::Value { selector })),
            b't' | b'f' | b'n' => {
                self.token = Token::Literal(LiteralToken {
                    literal: match byte {
                        b't' => Literal::True,
                        b'f' => Literal::False,
                        _ => Literal::Null,
                    },
                    offset: 1,
                })
            }
            b'-' | b'0'..=b'9' => {
                let mut token = NumberToken::new();
                if byte != b'-' {
                    token.byte(byte)?;
                }
                self.token = Token::Number(token);
            }
            _ => return Err(fail("JSON value is absent or invalid")),
        }
        Ok(())
    }
    fn idle(&mut self, byte: u8, values: [&Value; 3]) -> Result<()> {
        if matches!(byte, b' ' | b'\t' | b'\r' | b'\n') {
            return Ok(());
        }
        if self.done {
            return Err(fail("trailing JSON content"));
        }
        if !self.started {
            if byte != b'{' {
                return Err(fail("Capture descriptor must be an object"));
            }
            self.started = true;
            return self.push(Frame::ObjectFirst);
        }
        let frame = *self
            .stack
            .last()
            .ok_or_else(|| fail("parser stack absent"))?;
        match frame {
            Frame::ObjectFirst if byte == b'}' => self.close(),
            Frame::ObjectFirst | Frame::ObjectKey => {
                if byte != b'"' {
                    return Err(fail("object key must be a string"));
                }
                self.token = Token::String(StringToken::new(Role::Key {
                    root: self.stack.len() == 1,
                }));
            }
            Frame::ObjectColon => {
                if byte != b':' {
                    return Err(fail("object colon absent"));
                }
                *self.stack.last_mut().unwrap() = Frame::ObjectValue;
            }
            Frame::ObjectValue => {
                *self.stack.last_mut().unwrap() = Frame::ObjectAfter;
                self.begin_value(byte, values)?;
            }
            Frame::ObjectAfter => match byte {
                b'}' => self.close(),
                b',' => *self.stack.last_mut().unwrap() = Frame::ObjectKey,
                _ => return Err(fail("object delimiter differs")),
            },
            Frame::ArrayFirst if byte == b']' => self.close(),
            Frame::ArrayFirst | Frame::ArrayValue => {
                *self.stack.last_mut().unwrap() = Frame::ArrayAfter;
                self.begin_value(byte, values)?;
            }
            Frame::ArrayAfter => match byte {
                b']' => self.close(),
                b',' => *self.stack.last_mut().unwrap() = Frame::ArrayValue,
                _ => return Err(fail("array delimiter differs")),
            },
        }
        Ok(())
    }
    fn feed(&mut self, bytes: &[u8], values: [&Value; 3]) -> Result<()> {
        for &byte in bytes {
            match std::mem::take(&mut self.token) {
                Token::Idle => self.idle(byte, values)?,
                Token::String(mut token) => {
                    if token.byte(byte, values)? {
                        if let Role::Key { root } = token.role {
                            *self
                                .stack
                                .last_mut()
                                .ok_or_else(|| fail("string key has no object"))? =
                                Frame::ObjectColon;
                            if root {
                                self.selector = token
                                    .candidates
                                    .iter()
                                    .enumerate()
                                    .find(|(index, matched)| {
                                        **matched && token.offset == SELECTORS[*index].len() as u64
                                    })
                                    .map(|(index, _)| index as u8);
                            }
                        }
                    } else {
                        self.token = Token::String(token);
                    }
                }
                Token::Number(mut token) => {
                    if token.byte(byte)? {
                        self.token = Token::Number(token);
                    } else {
                        self.idle(byte, values)?;
                    }
                }
                Token::Literal(mut token) => {
                    if token.literal.bytes().get(token.offset as usize) != Some(&byte) {
                        return Err(fail("invalid JSON literal"));
                    }
                    token.offset += 1;
                    if (token.offset as usize) < token.literal.bytes().len() {
                        self.token = Token::Literal(token);
                    }
                }
            }
        }
        Ok(())
    }
    fn finish(&self) -> Result<()> {
        self.check()?;
        if !self.done
            || !self.stack.is_empty()
            || !matches!(self.token, Token::Idle)
            || !self.seen.iter().all(|v| *v)
        {
            return Err(fail("JSON or Capture selectors are incomplete"));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::native_blocks::JsonBuilder;
    use serde_json::json;
    use std::collections::BTreeMap;
    #[derive(Default)]
    struct Memory(BTreeMap<String, Vec<u8>>);
    impl BlockIo for Memory {
        fn read_block(&mut self, digest: &str) -> Result<Vec<u8>> {
            self.0
                .get(digest)
                .cloned()
                .ok_or_else(|| fail("test block absent"))
        }
        fn write_block(&mut self, bytes: &[u8]) -> Result<String> {
            let digest = crate::model::digest(bytes);
            self.0.insert(digest.clone(), bytes.to_vec());
            Ok(digest)
        }
    }
    fn selectors() -> Value {
        json!({"id":"capture:α","origin_epoch_id":null,"capture_kind":"output"})
    }
    fn parse(bytes: &[u8], chunk: usize) -> Result<()> {
        let values = selectors();
        let values = expected(&values)?;
        let mut parser = Parser::default();
        for bytes in bytes.chunks(chunk) {
            parser.feed(bytes, values)?;
            parser.check()?;
            parser = serde_json::from_slice(&serde_json::to_vec(&parser).unwrap()).unwrap();
        }
        parser.finish()
    }
    #[test]
    fn selectors_and_utf8_cross_every_checkpoint_boundary() {
        let bytes=br#"{"id":"capture:\u03b1","origin_epoch_id":null,"capture_kind":"output","extra":[true,false,-0.0,1.7976931348623157e308,{"giant-value":"\ud83d\ude80"}]}"#;
        for chunk in 1..=bytes.len() {
            parse(bytes, chunk).unwrap();
        }
        parse(
            "{\"id\":\"capture:α\",\"origin_epoch_id\":null,\"capture_kind\":\"output\"}"
                .as_bytes(),
            1,
        )
        .unwrap();
    }
    #[test]
    fn malformed_syntax_and_selectors_fail() {
        let prefix =
            r#"{"id":"capture:\u03b1","origin_epoch_id":null,"capture_kind":"output","extra":"#;
        for suffix in [
            "[1,]}",
            "{\"a\":1,}}",
            "01}",
            "1e}",
            "1.}",
            "1e309}",
            "1.7976931348623159e308}",
            "\"\\ud800\"}",
            "true}false",
        ] {
            assert!(parse(format!("{prefix}{suffix}").as_bytes(), 1).is_err());
        }
        for bytes in [
            r#"{"id":"capture:wrong","origin_epoch_id":null,"capture_kind":"output"}"#,
            r#"{"id":"capture:\u03b1","origin_epoch_id":null,"capture_kind":"output","\u0069d":"capture:\u03b1"}"#,
            r#"{"id":"capture:\u03b1","origin_epoch_id":null}"#,
            r#"{"id":"capture:\u03b1","origin_epoch_id":false,"capture_kind":"output"}"#,
        ] {
            assert!(parse(bytes.as_bytes(), 1).is_err());
        }
    }
    #[test]
    fn large_ignored_strings_keys_and_integers_are_not_materialized() {
        let mut bytes =
            br#"{"id":"capture:\u03b1","origin_epoch_id":null,"capture_kind":"output",""#.to_vec();
        bytes.extend(std::iter::repeat_n(b'x', CHUNK_BYTES + 1));
        bytes.extend_from_slice(b"\":\"");
        bytes.extend(std::iter::repeat_n(b'y', CHUNK_BYTES + 1));
        bytes.extend_from_slice(b"\",\"number\":");
        bytes.extend(std::iter::repeat_n(b'9', CHUNK_BYTES + 1));
        bytes.push(b'}');
        parse(&bytes, 4093).unwrap();
    }
    #[test]
    fn float_overflow_midpoint_and_nesting_envelope() {
        let prefix =
            r#"{"id":"capture:\u03b1","origin_epoch_id":null,"capture_kind":"output","extra":"#;
        let boundary = std::str::from_utf8(FLOAT_OVERFLOW).unwrap();
        assert!(parse(format!("{prefix}{boundary}.0}}").as_bytes(), 7).is_err());
        parse(format!("{prefix}{boundary}}}").as_bytes(), 7).unwrap();
        for token in [
            "0e99999999999999999999999999999999999999999999999",
            "1e-99999999999999999999999999999999999999999999999",
            "-1.7976931348623157e308",
        ] {
            parse(format!("{prefix}{token}}}").as_bytes(), 7).unwrap();
        }
        for depth in [126, 127] {
            let bytes = format!("{prefix}{}0{}}}", "[".repeat(depth), "]".repeat(depth));
            assert_eq!(parse(bytes.as_bytes(), 1).is_ok(), depth == 126);
        }
    }
    #[test]
    fn durable_steps_bind_exact_bytes_and_selectors() {
        let bytes=br#"{"id":"capture:\u03b1","origin_epoch_id":null,"capture_kind":"output","other":"\ud83d\ude80"}"#;
        let values = selectors();
        let mut io = Memory::default();
        let mut builder = JsonBuilder::default();
        for (offset, chunk) in bytes.chunks(3).enumerate() {
            builder.append(&mut io, (offset * 3) as u64, chunk).unwrap();
        }
        let reference = builder.finish(&mut io).unwrap();
        let mut checkpoint: Option<CaptureCheckpoint> = None;
        loop {
            let step = validate_capture_step(&mut io, &reference, &values, checkpoint.as_ref(), 1)
                .unwrap();
            assert_eq!(
                step.checkpoint.offset,
                checkpoint.as_ref().map_or(1, |old| old.offset + 1)
            );
            if let Some(receipt) = step.receipt {
                receipt.check(&reference, &values).unwrap();
                let repeated =
                    validate_capture_step(&mut io, &reference, &values, Some(&step.checkpoint), 1)
                        .unwrap();
                assert_eq!(repeated.checkpoint.offset, step.checkpoint.offset);
                assert!(repeated.receipt.is_some());
                break;
            }
            checkpoint = Some(
                serde_json::from_slice(&serde_json::to_vec(&step.checkpoint).unwrap()).unwrap(),
            );
        }
        let mut changed = values.clone();
        changed["id"] = json!("capture:changed");
        assert!(
            validate_capture_step(&mut io, &reference, &changed, checkpoint.as_ref(), 1).is_err()
        );
        let mut wrong_offset = checkpoint.clone().unwrap();
        wrong_offset.offset -= 1;
        assert!(
            validate_capture_step(&mut io, &reference, &values, Some(&wrong_offset), 1).is_err()
        );
        let mut wrong = reference.clone();
        wrong.sha256 = "0".repeat(64);
        assert!(validate_capture(&mut io, &wrong, &values).is_err());
        io.0.get_mut(&reference.tree.digest).unwrap()[0] ^= 1;
        assert!(validate_capture(&mut io, &reference, &values).is_err());
    }
}
