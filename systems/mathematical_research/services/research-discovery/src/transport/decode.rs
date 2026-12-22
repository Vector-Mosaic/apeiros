//! Compression boundaries for read-only structured capture descriptions.
//! The only accepted nested archive representation is a header observation
//! plus a digest-bound sibling manifest. Never open an archive member.
use super::shape::{Description, describe};
use crate::sha256;
use flate2::{Decompress, FlushDecompress, Status};
use std::io::Read;

const MAX_OUTPUT: usize = 64 * 1024 * 1024;
const PREFIX: usize = 512;

pub(super) enum Body {
    Json {
        view: Description,
        bytes: usize,
        digest: String,
    },
    Container(&'static str),
}

pub(super) struct Decoded {
    pub compression: &'static str,
    pub body: Body,
}

fn signature(raw: &[u8]) -> Option<&'static str> {
    if [b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"]
        .iter()
        .any(|p| raw.starts_with(*p))
    {
        return Some("ZIP");
    }
    if raw.get(257..262) == Some(b"ustar") {
        return Some("tar");
    }
    for (magic, name) in [
        (b"\x1f\x8b".as_slice(), "gzip"),
        (b"7z\xbc\xaf\x27\x1c", "7-Zip"),
        (b"BZh", "bzip2"),
        (b"\xfd7zXZ\0", "XZ"),
        (b"Rar!\x1a\x07", "RAR"),
    ] {
        if raw.starts_with(magic) {
            return Some(name);
        }
    }
    None
}

fn structured(output: &[u8]) -> Option<Body> {
    if let Some(container) = signature(output) {
        return Some(Body::Container(container));
    }
    Some(Body::Json {
        view: describe(output)?,
        bytes: output.len(),
        digest: sha256(output),
    })
}

fn zlib(input: &[u8]) -> Option<Body> {
    let mut decoder = Decompress::new(true);
    let mut scratch = [0_u8; 32 * 1024];
    let mut output = Vec::new();
    loop {
        let offset = decoder.total_in() as usize;
        let capacity = if output.len() < PREFIX {
            PREFIX - output.len()
        } else {
            scratch.len()
        };
        let status = decoder
            .decompress(
                &input[offset..],
                &mut scratch[..capacity],
                FlushDecompress::None,
            )
            .ok()?;
        let size = decoder.total_out() as usize;
        if size > MAX_OUTPUT
            || (size == output.len()
                && offset == decoder.total_in() as usize
                && status != Status::StreamEnd)
        {
            return None;
        }
        output.extend_from_slice(&scratch[..size - output.len()]);
        if size == PREFIX && signature(&output).is_some() {
            // No manifest format for zlib-wrapped archives is enrolled.
            return None;
        }
        if status == Status::StreamEnd {
            // A short stream, extra block or trailing bytes give no warrant
            // to reinterpret the capture.
            return (decoder.total_in() as usize == input.len())
                .then(|| structured(&output))
                .flatten();
        }
    }
}

fn zstandard(input: &[u8]) -> Option<Body> {
    if zstd::zstd_safe::find_frame_compressed_size(input).ok()? != input.len() {
        return None;
    }
    let mut decoder = zstd::stream::read::Decoder::with_buffer(input)
        .ok()?
        .single_frame();
    decoder.window_log_max(24).ok()?;
    let mut output = Vec::new();
    decoder
        .by_ref()
        .take(PREFIX as u64)
        .read_to_end(&mut output)
        .ok()?;
    if let Some(container) = signature(&output) {
        return Some(Body::Container(container));
    }
    decoder
        .take((MAX_OUTPUT + 1 - output.len()) as u64)
        .read_to_end(&mut output)
        .ok()?;
    if output.len() > MAX_OUTPUT {
        return None;
    }
    structured(&output)
}

pub(super) fn decode(input: &[u8]) -> Option<Decoded> {
    if input.starts_with(b"\x28\xb5\x2f\xfd") {
        return Some(Decoded {
            compression: "zstd",
            body: zstandard(input)?,
        });
    }
    if input.len() < 6
        || input[0] & 0x0f != 8
        || input[0] >> 4 > 7
        || input[1] & 0x20 != 0
        || u16::from_be_bytes([input[0], input[1]]) % 31 != 0
    {
        return None;
    }
    Some(Decoded {
        compression: "zlib",
        body: zlib(input)?,
    })
}
