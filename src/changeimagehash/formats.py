"""Format-aware ways to make a file's bytes unique without changing what it shows.

A small payload is written where the format allows it: a PNG text chunk, a
JPEG comment or a GIF comment extension, so the result is still a valid file.
Every other format gets the payload appended after the image data, which
decoders skip.

The payload starts with a marker and carries a checksum of the original file.
That lets ``strip`` find it later and prove that removing it gives back the
exact original bytes. A payload can also be plain random text without a marker;
such a change cannot be undone.
"""

from __future__ import annotations

import re
import struct
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Keyword of the PNG tEXt chunk we add, so the chunk is easy to recognise.
PNG_KEYWORD = b"ChangeImageHash"
# Standard keyword used instead when the payload has no marker.
PNG_PLAIN_KEYWORD = b"Comment"

# Human-readable names for the methods, shown in the CLI and the app.
METHOD_PNG = "PNG text chunk"
METHOD_JPEG = "JPEG comment"
METHOD_GIF = "GIF comment"
METHOD_APPEND = "Appended bytes"

MARKER_START = b"CIH:"

# CIH:<crc32 of the original>:<GIF version, or "-">:<32 hex characters>
PAYLOAD_PATTERN = re.compile(rb"CIH:([0-9a-f]{8}):([79-]):[0-9a-f]{32}")


class FormatError(ValueError):
    """Raised when a file looks like a known format but its structure is broken."""


@dataclass(frozen=True)
class Plan:
    """Where a payload goes: the new file is ``head + build_tail(payload)``.

    Keeping the unchanged head separate lets the MD5 prefix search hash it
    only once, instead of once per attempt.
    """

    head: bytes
    build_tail: Callable[[bytes], bytes]
    method: str


def detect_format(data: bytes) -> str:
    """Return a short format name based on the file's magic bytes."""
    if data.startswith(PNG_SIGNATURE):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:2] == b"BM":
        return "bmp"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    return "other"


def make_payload(original: bytes, nonce: str) -> bytes:
    """Build the payload for ``original``; ``nonce`` is 32 hex characters."""
    version = "-"
    if detect_format(original) == "gif":
        version = chr(original[4])  # "7" or "9", needed to undo the 89a upgrade
    return f"CIH:{zlib.crc32(original):08x}:{version}:{nonce}".encode("ascii")


# ------------------------------------------------------------------ inserting


def _png_end(data: bytes) -> int:
    """Return the offset of IEND, the last chunk of every PNG."""
    pos = len(PNG_SIGNATURE)
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        if data[pos + 4 : pos + 8] == b"IEND":
            return pos
        # Each chunk is: 4 bytes length + 4 bytes type + data + 4 bytes CRC.
        pos += 12 + length
    raise FormatError("PNG file has no IEND chunk")


def _png_chunk(payload: bytes) -> bytes:
    keyword = PNG_KEYWORD if payload.startswith(MARKER_START) else PNG_PLAIN_KEYWORD
    body = keyword + b"\x00" + payload
    crc = zlib.crc32(b"tEXt" + body)
    return struct.pack(">I", len(body)) + b"tEXt" + body + struct.pack(">I", crc)


def _jpeg_headers_end(data: bytes) -> int:
    """Return the offset after the leading APPn segments.

    JFIF and EXIF readers expect their APP0/APP1 segment to come straight
    after the SOI marker, so the comment goes after those instead of before.
    An MPF segment stays behind the comment: phones use it to find extra images
    (HDR layer, depth map) by their distance from it, which must not change.
    """
    pos = 2  # skip the SOI marker (FF D8)
    while pos + 4 <= len(data) and data[pos] == 0xFF and 0xE0 <= data[pos + 1] <= 0xEF:
        if data.startswith(b"MPF\x00", pos + 4):
            break
        (length,) = struct.unpack(">H", data[pos + 2 : pos + 4])
        pos += 2 + length
    if pos > len(data):
        raise FormatError("JPEG segment runs past the end of the file")
    return pos


def _jpeg_segment(payload: bytes) -> bytes:
    # The segment length field counts itself (2 bytes) but not the marker.
    return b"\xff\xfe" + struct.pack(">H", len(payload) + 2) + payload


def _gif_block(payload: bytes) -> bytes:
    # 0x21 0xFE starts a comment extension; a zero-length sub-block ends it.
    return b"\x21\xfe" + bytes([len(payload)]) + payload + b"\x00"


def plan_injection(data: bytes, *, short_tail: bool = False) -> Plan:
    """Decide where the payload goes in ``data``.

    With ``short_tail`` the payload is always close to the end of the file,
    which keeps the MD5 prefix search fast. JPEG files then get the payload
    appended, because their comment sits before all of the image data.
    """
    kind = detect_format(data)
    if kind == "png":
        pos = _png_end(data)
        rest = data[pos:]
        return Plan(data[:pos], lambda payload: _png_chunk(payload) + rest, METHOD_PNG)
    if kind == "jpeg" and not short_tail:
        pos = _jpeg_headers_end(data)
        rest = data[pos:]
        return Plan(data[:pos], lambda payload: _jpeg_segment(payload) + rest, METHOD_JPEG)
    if kind == "gif" and data.endswith(b"\x3b"):
        # Comments were added in GIF89a, a strict superset of GIF87a, so
        # older files simply get their version bumped.
        head = b"GIF89a" + data[6:-1]
        return Plan(head, lambda payload: _gif_block(payload) + b"\x3b", METHOD_GIF)
    return Plan(data, lambda payload: payload, METHOD_APPEND)


def inject(data: bytes, payload: bytes) -> tuple[bytes, str]:
    """Return ``(new_data, method)`` with ``payload`` hidden inside ``data``."""
    plan = plan_injection(data)
    return plan.head + plan.build_tail(payload), plan.method


# ------------------------------------------------------------------- removing


def _removals(data: bytes, match: re.Match[bytes]) -> Iterator[bytes]:
    """Yield ``data`` without the payload, for each container that fits around it."""
    payload, start, end = match.group(), match.start(), match.end()
    for block in (_png_chunk(payload), _jpeg_segment(payload), _gif_block(payload)):
        block_start = start - block.index(payload)
        if block_start >= 0 and data.startswith(block, block_start):
            yield data[:block_start] + data[block_start + len(block) :]
    if end == len(data):
        yield data[:start]


def strip(data: bytes) -> bytes | None:
    """Return the original bytes, or ``None`` if they cannot be recovered.

    The checksum in the payload must match, so a file that was edited after
    its hash was changed is refused instead of being restored incorrectly.
    """
    for match in PAYLOAD_PATTERN.finditer(data):
        checksum, version = int(match.group(1), 16), match.group(2)
        for candidate in _removals(data, match):
            if version == b"7" and candidate.startswith(b"GIF89a"):
                candidate = b"GIF87a" + candidate[6:]
            if zlib.crc32(candidate) == checksum:
                return candidate
    return None
