"""Lossless physical encoding of authenticated owner-content page bytes.

The Store owns admission of the storage generation. This module changes neither
the logical page JSON nor its digest and does not read or mutate a database.
Plaintext rows remain readable; a compressed row is an explicitly versioned BLOB.
"""
from __future__ import annotations

import sys
import zlib


_MAGIC = b"VMRHOCI\x01"
_LENGTH_BYTES = 8
_HEADER_BYTES = len(_MAGIC) + _LENGTH_BYTES
_MIN_COMPRESS_BYTES = 256


def encode_page_bytes(raw: bytes, *, compressed: bool) -> str | bytes:
    """Use fast compression only when the complete stored value is smaller."""
    if type(raw) is not bytes or type(compressed) is not bool:
        raise TypeError("invalid owner-content storage input")
    if compressed and len(raw) >= _MIN_COMPRESS_BYTES:
        packed = zlib.compress(raw, level=1)
        if _HEADER_BYTES + len(packed) < len(raw):
            return _MAGIC + len(raw).to_bytes(_LENGTH_BYTES, "big") + packed
    return raw.decode("utf-8")


def decode_page_bytes(value: str | bytes) -> bytes:
    """Recover the exact bytes; reject partial streams or extra framed data.

    The length bounds decompression to this object's declared extent, not a
    scientific-field cap. The caller still authenticates canonical JSON, domain,
    profile and digest before using the page or admitting it to its cache.
    """
    if type(value) is str:
        return value.encode("utf-8")
    if (type(value) is not bytes or len(value) <= _HEADER_BYTES
            or not value.startswith(_MAGIC)):
        raise ValueError("invalid owner-content storage encoding")
    expected = int.from_bytes(value[len(_MAGIC):_HEADER_BYTES], "big")
    if not 0 < expected < sys.maxsize:
        raise ValueError("invalid owner-content decoded length")
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(value[_HEADER_BYTES:], expected + 1)
    except zlib.error as exc:
        raise ValueError("invalid owner-content compressed stream") from exc
    if (len(raw) != expected or not decoder.eof
            or decoder.unused_data or decoder.unconsumed_tail):
        raise ValueError("owner-content compressed extent differs")
    return raw
