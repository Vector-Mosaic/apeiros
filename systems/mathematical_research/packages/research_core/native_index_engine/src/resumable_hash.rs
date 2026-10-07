//! Exact SHA-256 with a portable, bounded durable checkpoint.
//!
//! `RHXSHA01` binds the public `SerializableState` format of sha2 0.11 (with
//! digest 0.11 / block-buffer 0.12), not a Rust memory layout. RustCrypto
//! documents compatibility of that format within compatible crate versions;
//! changing it requires a new codec and an explicit retained-state decision.
//! Hashing, buffering and padding remain owned by sha2, including acceleration.
//!
//! The checksum detects accidental corruption; it is NOT authentication. The
//! caller must bind and durably commit the state with the exact input identity,
//! cursor and output transaction. Neither this helper nor a checksum proves
//! that a supplied chaining state represents a particular source. State contains
//! up to 63 source bytes: keep it in protected checkpoint storage, never logs.
use sha2::digest::common::hazmat::{SerializableState, SerializedState};
use sha2::{Digest, Sha256};
use std::fmt;

const MAGIC: &[u8; 8] = b"RHXSHA01";
const PAYLOAD_OFFSET: usize = 24;
const PAYLOAD_LEN: usize = 104;
const DIGEST_OFFSET: usize = PAYLOAD_OFFSET + PAYLOAD_LEN;
const CHECKSUM_OFFSET: usize = DIGEST_OFFSET + 32;
pub const STATE_LEN: usize = CHECKSUM_OFFSET + 32;
/// Per-call work/transport budget, not a bound on the cumulative input size.
/// Callers can split input at any byte; durable state preserves the exact hash.
pub const MAX_CHUNK_BYTES: usize = 64 * 1024 * 1024;
/// SHA-256's standard byte-aligned input domain is strictly below 2^64 bits.
const MAX_MESSAGE_BYTES: u64 = u64::MAX / 8;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    InvalidState,
    UnsupportedCodec,
    LengthOverflow,
    ChunkTooLarge,
    AlreadyFinalized,
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::InvalidState => "invalid SHA-256 checkpoint",
            Self::UnsupportedCodec => "unsupported SHA-256 checkpoint codec",
            Self::LengthOverflow => "SHA-256 message length exceeds its bit-length domain",
            Self::ChunkTooLarge => "SHA-256 chunk exceeds the per-call transport budget",
            Self::AlreadyFinalized => "SHA-256 checkpoint is already finalized",
        })
    }
}

impl std::error::Error for Error {}

pub struct Step {
    pub state: Vec<u8>,
    pub digest: Option<[u8; 32]>,
}

// Do not accidentally print the pending source bytes or digest through a
// caller's error/debug path. The explicit result fields remain available.
impl fmt::Debug for Step {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Sha256Step")
            .field("state_len", &self.state.len())
            .field("finalized", &self.digest.is_some())
            .finish()
    }
}

struct Checkpoint {
    hasher: Sha256,
    bytes: u64,
    digest: Option<[u8; 32]>,
}

fn exact_digest(hasher: Sha256) -> [u8; 32] {
    hasher.finalize().into()
}

fn new_payload() -> Result<SerializedState<Sha256>, Error> {
    let payload = Sha256::new().serialize();
    if payload.len() != PAYLOAD_LEN {
        return Err(Error::UnsupportedCodec);
    }
    Ok(payload)
}

fn decode(state: &[u8]) -> Result<Checkpoint, Error> {
    if state.len() != STATE_LEN {
        return Err(Error::InvalidState);
    }
    if &state[..8] != MAGIC {
        return Err(Error::UnsupportedCodec);
    }
    if state[8] > 1 || state[9..16].iter().any(|&byte| byte != 0) {
        return Err(Error::InvalidState);
    }
    let checksum: [u8; 32] = Sha256::digest(&state[..CHECKSUM_OFFSET]).into();
    if state[CHECKSUM_OFFSET..] != checksum {
        return Err(Error::InvalidState);
    }
    let bytes = u64::from_be_bytes(state[16..24].try_into().unwrap());
    if bytes > MAX_MESSAGE_BYTES {
        return Err(Error::LengthOverflow);
    }
    let mut payload = new_payload()?;
    let initial = payload.clone();
    payload.copy_from_slice(&state[PAYLOAD_OFFSET..DIGEST_OFFSET]);

    // sha2 0.11's portable core stores eight LE chaining words then the LE
    // number of complete 64-byte blocks. The eager buffer stores its length
    // byte then at most 63 bytes; the unused tail must be zero. Validate before
    // library finalization, whose bit-length arithmetic assumes valid counts.
    let blocks = u64::from_le_bytes(payload[32..40].try_into().unwrap());
    let pending = u64::from(payload[40]);
    if pending >= 64 {
        return Err(Error::InvalidState);
    }
    let represented = blocks
        .checked_mul(64)
        .and_then(|n| n.checked_add(pending))
        .ok_or(Error::LengthOverflow)?;
    if represented != bytes {
        return Err(Error::InvalidState);
    }
    if blocks == 0 && payload[..32] != initial[..32] {
        return Err(Error::InvalidState);
    }
    let hasher = Sha256::deserialize(&payload).map_err(|_| Error::InvalidState)?;
    let digest = if state[8] == 1 {
        let stored: [u8; 32] = state[DIGEST_OFFSET..CHECKSUM_OFFSET].try_into().unwrap();
        if exact_digest(hasher.clone()) != stored {
            return Err(Error::InvalidState);
        }
        Some(stored)
    } else {
        if state[DIGEST_OFFSET..CHECKSUM_OFFSET]
            .iter()
            .any(|&byte| byte != 0)
        {
            return Err(Error::InvalidState);
        }
        None
    };
    Ok(Checkpoint {
        hasher,
        bytes,
        digest,
    })
}

fn encode(checkpoint: &Checkpoint) -> Result<Vec<u8>, Error> {
    let payload = checkpoint.hasher.serialize();
    if payload.len() != PAYLOAD_LEN {
        return Err(Error::UnsupportedCodec);
    }
    let mut state = vec![0; STATE_LEN];
    state[..8].copy_from_slice(MAGIC);
    state[8] = u8::from(checkpoint.digest.is_some());
    state[16..24].copy_from_slice(&checkpoint.bytes.to_be_bytes());
    state[PAYLOAD_OFFSET..DIGEST_OFFSET].copy_from_slice(&payload);
    if let Some(digest) = checkpoint.digest {
        state[DIGEST_OFFSET..CHECKSUM_OFFSET].copy_from_slice(&digest);
    }
    let checksum: [u8; 32] = Sha256::digest(&state[..CHECKSUM_OFFSET]).into();
    state[CHECKSUM_OFFSET..].copy_from_slice(&checksum);
    Ok(state)
}

/// Consume exactly one bounded chunk, returning a portable checkpoint and,
/// only when requested, the ordinary SHA-256 digest of the complete input.
///
/// `None` starts a new stream; `Some(&[])` is malformed, not a reset. Every
/// call is functional: reusing the same prior state/chunk returns the same
/// result, and an error does not mutate it. The caller atomically commits
/// returned state with its source cursor; it must not append a replayed chunk
/// to the already-advanced state.
///
/// Finalization is terminal. The sole accepted use of finalized state is an
/// empty `finalize=true` readback/replay, yielding identical state and digest.
pub fn step(state: Option<&[u8]>, chunk: &[u8], finalize: bool) -> Result<Step, Error> {
    if chunk.len() > MAX_CHUNK_BYTES {
        return Err(Error::ChunkTooLarge);
    }
    let mut checkpoint = match state {
        Some(state) => decode(state)?,
        None => Checkpoint {
            hasher: Sha256::new(),
            bytes: 0,
            digest: None,
        },
    };
    if let Some(digest) = checkpoint.digest {
        if !finalize || !chunk.is_empty() {
            return Err(Error::AlreadyFinalized);
        }
        return Ok(Step {
            state: state.unwrap().to_vec(),
            digest: Some(digest),
        });
    }
    let chunk_len = u64::try_from(chunk.len()).map_err(|_| Error::LengthOverflow)?;
    let total = checkpoint
        .bytes
        .checked_add(chunk_len)
        .ok_or(Error::LengthOverflow)?;
    if total > MAX_MESSAGE_BYTES {
        return Err(Error::LengthOverflow);
    }
    checkpoint.hasher.update(chunk);
    checkpoint.bytes = total;
    checkpoint.digest = finalize.then(|| exact_digest(checkpoint.hasher.clone()));
    Ok(Step {
        state: encode(&checkpoint)?,
        digest: checkpoint.digest,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hex(bytes: &[u8]) -> String {
        bytes.iter().map(|byte| format!("{byte:02x}")).collect()
    }

    fn rechecksum(state: &mut [u8]) {
        let checksum: [u8; 32] = Sha256::digest(&state[..CHECKSUM_OFFSET]).into();
        state[CHECKSUM_OFFSET..].copy_from_slice(&checksum);
    }

    #[test]
    fn known_sha256_vectors() {
        for (input, expected) in [
            (
                &b""[..],
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            ),
            (
                &b"abc"[..],
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            ),
            (
                &b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"[..],
                "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
            ),
        ] {
            let result = step(None, input, true).unwrap();
            assert_eq!(hex(&result.digest.unwrap()), expected);
            assert_eq!(result.state.len(), STATE_LEN);
        }
        let input = vec![b'a'; 1_000_000];
        let mut state = None;
        for chunk in input.chunks(997) {
            state = Some(step(state.as_deref(), chunk, false).unwrap().state);
        }
        let result = step(state.as_deref(), &[], true).unwrap();
        assert_eq!(
            hex(&result.digest.unwrap()),
            "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"
        );
    }

    #[test]
    fn every_boundary_reopens_to_identical_result() {
        let input: Vec<u8> = (0..4097).map(|n| (n * 73 + 19) as u8).collect();
        for len in [0, 1, 55, 56, 63, 64, 65, 119, 120, 127, 128, 129, 4097] {
            let expected = step(None, &input[..len], true).unwrap();
            assert_eq!(
                expected.digest.unwrap(),
                <[u8; 32]>::from(Sha256::digest(&input[..len]))
            );
            for width in [1, 7, 55, 56, 63, 64, 65, 127, 257, 1024] {
                let mut state = None;
                for chunk in input[..len].chunks(width) {
                    let result = step(state.as_deref(), chunk, false).unwrap();
                    assert!(result.digest.is_none());
                    state = Some(result.state);
                }
                let result = step(state.as_deref(), &[], true).unwrap();
                assert_eq!(
                    result.state, expected.state,
                    "length {len}, chunk width {width}"
                );
                assert_eq!(result.digest, expected.digest);
            }
        }
    }

    #[test]
    fn checkpoint_codec_has_portable_golden_prefix() {
        let result = step(None, b"abc", false).unwrap();
        assert_eq!(
            hex(&result.state[..PAYLOAD_OFFSET]),
            "524858534841303100000000000000000000000000000003"
        );
        assert_eq!(
            hex(&result.state[PAYLOAD_OFFSET..PAYLOAD_OFFSET + 44]),
            concat!(
                "67e6096a85ae67bb72f36e3c3af54fa57f520e518c68059babd9831f19cde05b",
                "000000000000000003616263"
            )
        );
        assert!(
            result.state[PAYLOAD_OFFSET + 44..CHECKSUM_OFFSET]
                .iter()
                .all(|&n| n == 0)
        );
        let resumed = step(Some(&result.state), b"def", true).unwrap();
        assert_eq!(
            resumed.digest.unwrap(),
            <[u8; 32]>::from(Sha256::digest(b"abcdef"))
        );
    }

    #[test]
    fn finalization_replay_is_terminal_and_idempotent() {
        let initial = step(None, b"ab", false).unwrap();
        let first = step(Some(&initial.state), b"c", true).unwrap();
        let repeated_request = step(Some(&initial.state), b"c", true).unwrap();
        assert_eq!(first.state, repeated_request.state);
        let replay = step(Some(&first.state), &[], true).unwrap();
        assert_eq!(first.state, replay.state);
        assert_eq!(first.digest, replay.digest);
        assert_eq!(
            step(Some(&first.state), b"d", true).unwrap_err(),
            Error::AlreadyFinalized
        );
        assert_eq!(
            step(Some(&first.state), &[], false).unwrap_err(),
            Error::AlreadyFinalized
        );
        let still_initial = step(Some(&initial.state), &[], false).unwrap();
        assert_eq!(still_initial.state, initial.state);
        assert!(still_initial.digest.is_none());
    }

    #[test]
    fn truncation_extension_corruption_and_unknown_codec_rejected() {
        let valid = step(None, b"private pending bytes", false).unwrap().state;
        for len in 0..STATE_LEN {
            assert_eq!(
                step(Some(&valid[..len]), &[], true).unwrap_err(),
                Error::InvalidState
            );
        }
        let mut extended = valid.clone();
        extended.push(0);
        assert_eq!(
            step(Some(&extended), &[], true).unwrap_err(),
            Error::InvalidState
        );
        for i in 8..STATE_LEN {
            let mut corrupted = valid.clone();
            corrupted[i] ^= 1;
            assert_eq!(
                step(Some(&corrupted), &[], true).unwrap_err(),
                Error::InvalidState
            );
        }
        let mut unknown = valid;
        unknown[7] = b'2';
        rechecksum(&mut unknown);
        assert_eq!(
            step(Some(&unknown), &[], true).unwrap_err(),
            Error::UnsupportedCodec
        );
    }

    #[test]
    fn valid_checksum_does_not_bypass_semantic_validation() {
        let valid = step(None, b"abc", false).unwrap().state;
        // Reserved byte, unknown flag, wrong byte count, impossible pending
        // length, dirty unused buffer, wrong initial IV, and active digest.
        for (offset, value) in [
            (9, 1),
            (8, 2),
            (23, 4),
            (PAYLOAD_OFFSET + 40, 64),
            (PAYLOAD_OFFSET + 40, 255),
            (PAYLOAD_OFFSET + 50, 1),
            (PAYLOAD_OFFSET, 0),
            (DIGEST_OFFSET, 1),
        ] {
            let mut invalid = valid.clone();
            invalid[offset] = value;
            rechecksum(&mut invalid);
            assert_eq!(
                step(Some(&invalid), &[], true).unwrap_err(),
                Error::InvalidState
            );
        }
        let mut invalid_final = step(None, b"abc", true).unwrap().state;
        invalid_final[DIGEST_OFFSET] ^= 1;
        rechecksum(&mut invalid_final);
        assert_eq!(
            step(Some(&invalid_final), &[], true).unwrap_err(),
            Error::InvalidState
        );
    }

    #[test]
    fn malformed_lengths_cannot_overflow_library_finalization() {
        let valid = step(None, &[], false).unwrap().state;
        let mut oversized = valid.clone();
        oversized[16..24].copy_from_slice(&(MAX_MESSAGE_BYTES + 1).to_be_bytes());
        rechecksum(&mut oversized);
        assert_eq!(
            step(Some(&oversized), &[], true).unwrap_err(),
            Error::LengthOverflow
        );

        for blocks in [1_u64 << 58, u64::MAX] {
            let mut overflowing_blocks = valid.clone();
            overflowing_blocks[PAYLOAD_OFFSET + 32..PAYLOAD_OFFSET + 40]
                .copy_from_slice(&blocks.to_le_bytes());
            rechecksum(&mut overflowing_blocks);
            assert_eq!(
                step(Some(&overflowing_blocks), &[], true).unwrap_err(),
                Error::LengthOverflow
            );
        }

        // A structurally admissible synthetic state at SHA-256's largest byte
        // length. It does not claim any actual source has this prefix/state.
        let mut last = valid;
        last[16..24].copy_from_slice(&MAX_MESSAGE_BYTES.to_be_bytes());
        last[PAYLOAD_OFFSET + 32..PAYLOAD_OFFSET + 40]
            .copy_from_slice(&(MAX_MESSAGE_BYTES / 64).to_le_bytes());
        last[PAYLOAD_OFFSET + 40] = (MAX_MESSAGE_BYTES % 64) as u8;
        rechecksum(&mut last);
        assert!(step(Some(&last), &[], true).unwrap().digest.is_some());
        assert_eq!(
            step(Some(&last), b"x", false).unwrap_err(),
            Error::LengthOverflow
        );
    }

    #[test]
    fn chunk_budget_and_diagnostics_do_not_expose_contents() {
        let too_large = vec![0; MAX_CHUNK_BYTES + 1];
        assert_eq!(
            step(None, &too_large, false).unwrap_err(),
            Error::ChunkTooLarge
        );
        let result = step(None, b"private pending bytes", false).unwrap();
        assert!(!format!("{result:?}").contains("private"));
        assert_eq!(
            Error::InvalidState.to_string(),
            "invalid SHA-256 checkpoint"
        );
    }
}
