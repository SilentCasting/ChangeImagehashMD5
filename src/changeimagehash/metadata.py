"""Remove metadata from images without decoding or re-encoding them.

Every format is walked block by block and only the blocks that describe the
image (EXIF, GPS, XMP, IPTC, comments, ...) are dropped, so the compressed
pixels stay byte-for-byte the same.

Three things are kept on purpose because they change how an image looks:
the colour profile, the resolution, and the EXIF orientation, which is written
back alone in a new minimal EXIF block.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Iterator

from changeimagehash.formats import PNG_SIGNATURE, FormatError, detect_format, strip

EXIF_HEADER = b"Exif\x00\x00"
TAG_ORIENTATION = 0x0112
TAG_EXIF_IFD = 0x8769
TAG_GPS_IFD = 0x8825
TAG_INTEROP_IFD = 0xA005

# PNG chunks that affect rendering. Critical chunks (upper-case first letter)
# are always kept; any other chunk is treated as metadata.
PNG_KEEP = frozenset(
    b"tRNS gAMA cHRM sRGB iCCP cICP mDCV cLLI sBIT bKGD pHYs hIST sPLT acTL fcTL fdAT".split()
)
PNG_NAMES = {b"eXIf": "EXIF", b"tIME": "Date", b"caBX": "Content Credentials"}

WEBP_KEEP = frozenset((b"VP8X", b"VP8 ", b"VP8L", b"ALPH", b"ANIM", b"ANMF", b"ICCP"))

# GIF application extensions that control looping or colours.
GIF_KEEP_APPS = frozenset((b"NETSCAPE2.0", b"ANIMEXTS1.0", b"ICCRGBG1012"))

# TIFF mixes metadata with tags needed to decode the image, so tags to remove are listed.
TIFF_NAMES = {
    TAG_EXIF_IFD: "EXIF",
    TAG_GPS_IFD: "GPS",
    700: "XMP",
    33723: "IPTC",
    34377: "Photoshop data",
    37724: "Photoshop data",
    # Position of the image on a map (GeoTIFF).
    **dict.fromkeys((33550, 33922, 34264, 34735, 34736, 34737), "Map location"),
    # Name, description, camera, software, date, author, host, copyright, app-specific notes.
    **dict.fromkeys(
        (269, 270, 271, 272, 285, 305, 306, 315, 316, 32781, 33432, 42112, 50838, 50839), "Text fields"
    ),
    **dict.fromkeys(range(40091, 40096), "Text fields"),
    # Camera settings that are sometimes stored outside of the EXIF block.
    **dict.fromkeys((33434, 33437, 34850, 34855, *range(36864, 37439), 37500, 37510, 42016), "EXIF"),
    **dict.fromkeys(range(42032, 42038), "EXIF"),
}
TIFF_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
TIFF_SUB_IFDS = 330
# Pairs of tags that hold the offsets and sizes of image data.
TIFF_IMAGE_DATA = ((273, 279), (324, 325), (513, 514))


def remove_metadata(data: bytes) -> tuple[bytes, list[str]]:
    """Return ``(new_data, removed)``; ``removed`` names what was found, without repeats."""
    removed: list[str] = []
    original = strip(data)
    if original is not None:
        data = original
        removed.append("Hash marker")

    cleaner = {
        "png": _clean_png,
        "jpeg": _clean_jpeg,
        "gif": _clean_gif,
        "webp": _clean_webp,
        "tiff": _clean_tiff,
    }
    kind = detect_format(data)
    if kind == "other":
        raise FormatError("metadata removal is not supported for this file type")
    if kind != "bmp":  # BMP has no metadata blocks
        try:
            data = cleaner[kind](data, removed)
        except (struct.error, IndexError) as exc:
            raise FormatError(f"{kind.upper()} file is damaged or cut off") from exc
    return data, list(dict.fromkeys(removed))


# ----------------------------------------------------------------------- EXIF


def _minimal_exif(orientation: int) -> bytes:
    """Build an EXIF block that holds nothing but the orientation."""
    entry = struct.pack(">HHIHH", TAG_ORIENTATION, 3, 1, orientation, 0)
    return b"MM\x00*" + struct.pack(">IH", 8, 1) + entry + b"\x00" * 4


def _clean_exif(exif: bytes, removed: list[str]) -> bytes:
    """Return the EXIF block to keep: only the orientation, or nothing at all."""
    orientation, has_gps = 1, False
    try:
        order = {b"II": "<", b"MM": ">"}[exif[:2]]
        (offset,) = struct.unpack_from(order + "I", exif, 4)
        (count,) = struct.unpack_from(order + "H", exif, offset)
        for index in range(count):
            position = offset + 2 + index * 12
            (tag,) = struct.unpack_from(order + "H", exif, position)
            if tag == TAG_ORIENTATION:
                (orientation,) = struct.unpack_from(order + "H", exif, position + 8)
            has_gps = has_gps or tag == TAG_GPS_IFD
    except (KeyError, struct.error):
        pass  # damaged EXIF: drop it, keeping an orientation that was already read

    kept = _minimal_exif(orientation) if 2 <= orientation <= 8 else b""
    if exif != kept:
        removed.append("EXIF")
        if has_gps:
            removed.append("GPS")
    return kept


# ------------------------------------------------------------------------ PNG


def png_chunks(data: bytes) -> Iterator[tuple[bytes, int, int]]:
    """Yield ``(type, start, end)`` of every chunk up to and including IEND."""
    pos = len(PNG_SIGNATURE)
    kind = b""
    while kind != b"IEND":
        (length,) = struct.unpack_from(">I", data, pos)
        kind = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if len(kind) < 4 or end > len(data):
            raise FormatError("PNG file is damaged or cut off")
        yield kind, pos, end
        pos = end


def _clean_png(data: bytes, removed: list[str]) -> bytes:
    out = [PNG_SIGNATURE]
    end = 0
    for kind, start, end in png_chunks(data):  # noqa: B007 (end is used after the loop)
        body = data[start + 8 : end - 4]
        if kind == b"eXIf":
            kept = _clean_exif(body, removed)
            if kept:
                # The CRC is only recomputed for this block; all others are copied as they are.
                out.append(_png_exif_chunk(kept))
        elif kind[0] & 0x20 and kind not in PNG_KEEP:
            if kind in (b"tEXt", b"zTXt", b"iTXt"):
                removed.append("XMP" if body.startswith(b"XML:com.adobe.xmp\x00") else "Text fields")
            else:
                removed.append(PNG_NAMES.get(kind, "Other data"))
        else:
            out.append(data[start:end])
    if end < len(data):
        removed.append("Data after the image")
    return b"".join(out)


def _png_exif_chunk(exif: bytes) -> bytes:
    return struct.pack(">I", len(exif)) + b"eXIf" + exif + struct.pack(">I", zlib.crc32(b"eXIf" + exif))


# ----------------------------------------------------------------------- JPEG


def jpeg_segments(data: bytes) -> Iterator[tuple[int, int, int]]:
    """Yield ``(marker, start, end)`` of every segment up to the end of the image.

    A "start of scan" segment includes the compressed pixels that follow it.
    """
    pos = 2
    while True:
        if data[pos] != 0xFF:
            raise FormatError("JPEG file is damaged")
        while data[pos + 1] == 0xFF:  # optional fill bytes before a marker
            pos += 1
        marker = data[pos + 1]
        if marker == 0xD9:  # end of image
            yield marker, pos, pos + 2
            return
        (length,) = struct.unpack_from(">H", data, pos + 2)
        end = pos + 2 + length
        if length < 2 or end > len(data):
            raise FormatError("JPEG file is damaged or cut off")
        if marker == 0xDA:
            end = _jpeg_scan_end(data, end)
        yield marker, pos, end
        pos = end


def _clean_jpeg(data: bytes, removed: list[str]) -> bytes:
    out = [b"\xff\xd8"]
    end = 0
    for marker, start, end in jpeg_segments(data):  # noqa: B007 (end is used after the loop)
        out.append(_clean_jpeg_segment(marker, data[start:end], removed))
    if end < len(data):
        removed.append("Data after the image")
    return b"".join(out)


def _jpeg_scan_end(data: bytes, pos: int) -> int:
    while True:
        pos = data.find(b"\xff", pos)
        if pos < 0 or pos + 1 >= len(data):
            raise FormatError("JPEG file is cut off")
        # FF 00 is an escaped pixel byte, FF D0-D7 are restart markers, FF FF is padding.
        following = data[pos + 1]
        if following == 0xFF:
            pos += 1
        elif following == 0x00 or 0xD0 <= following <= 0xD7:
            pos += 2
        else:
            return pos


def _clean_jpeg_segment(marker: int, segment: bytes, removed: list[str]) -> bytes:
    """Return the segment, a reduced version of it, or nothing."""
    body = segment[4:]
    if marker == 0xFE:
        removed.append("Comment")
        return b""
    if not 0xE0 <= marker <= 0xEF:
        return segment  # tables, frame headers and scans

    if marker == 0xE0 and body.startswith(b"JFIF\x00") and len(body) >= 14:
        if body[12:] == b"\x00\x00":
            return segment
        removed.append("Thumbnail")
        return b"\xff\xe0" + struct.pack(">H", 16) + body[:12] + b"\x00\x00"
    if marker == 0xEE and body.startswith(b"Adobe"):
        return segment  # tells decoders which colour transform to use
    if marker == 0xE2 and body.startswith(b"ICC_PROFILE\x00"):
        return segment
    if marker == 0xE1 and body.startswith(EXIF_HEADER):
        kept = _clean_exif(body[len(EXIF_HEADER) :], removed)
        if not kept:
            return b""
        return b"\xff\xe1" + struct.pack(">H", len(kept) + 8) + EXIF_HEADER + kept

    if marker == 0xE1 and body.startswith(b"http://ns.adobe.com/x"):
        removed.append("XMP")
    elif marker == 0xED:
        removed.append("Photoshop data / IPTC")
    elif marker == 0xEB and b"c2pa" in body:
        removed.append("Content Credentials")
    else:
        removed.append("Thumbnail" if body.startswith(b"JFXX") else "Other data")
    return b""


# ------------------------------------------------------------------------ GIF


def gif_blocks(data: bytes) -> Iterator[tuple[int, int, int]]:
    """Yield ``(kind, start, end)`` of every block after the header, including the trailer."""
    pos = 13 + _gif_palette_size(data[10])
    while True:
        start, kind = pos, data[pos]
        if kind == 0x3B:  # trailer
            yield kind, start, start + 1
            return
        if kind == 0x2C:  # image: 10 byte header, optional palette, LZW code size, data
            pos = _gif_skip_blocks(data, pos + 11 + _gif_palette_size(data[pos + 9]))
        elif kind == 0x21:  # extension
            pos = _gif_skip_blocks(data, pos + 2)
        else:
            raise FormatError("GIF file is damaged")
        yield kind, start, pos


def _clean_gif(data: bytes, removed: list[str]) -> bytes:
    out: list[bytes] = []
    end = 0
    for kind, start, end in gif_blocks(data):  # noqa: B007 (end is used after the loop)
        if not out:
            out.append(data[:start])  # header and palette
        app = data[start + 3 : start + 14]
        if kind == 0x21 and data[start + 1] == 0xFE:
            removed.append("Comment")
        elif kind == 0x21 and data[start + 1] == 0xFF and app not in GIF_KEEP_APPS:
            removed.append("XMP" if app == b"XMP DataXMP" else "Other data")
        else:
            out.append(data[start:end])
    if end < len(data):
        removed.append("Data after the image")
    return b"".join(out)


def _gif_palette_size(flags: int) -> int:
    return 3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0


def _gif_skip_blocks(data: bytes, pos: int) -> int:
    """Skip a chain of length-prefixed sub-blocks, which ends with an empty one."""
    while data[pos]:
        pos += data[pos] + 1
    return pos + 1


# ----------------------------------------------------------------------- WEBP


def webp_chunks(data: bytes) -> tuple[list[tuple[bytes, bytes]], int]:
    """Return all ``(type, body)`` chunks and the offset where the file should end."""
    (riff_size,) = struct.unpack_from("<I", data, 4)
    file_end = 8 + riff_size
    if file_end > len(data):
        raise FormatError("WEBP file is cut off")
    chunks: list[tuple[bytes, bytes]] = []
    pos = 12
    while pos + 8 <= file_end:
        (size,) = struct.unpack_from("<I", data, pos + 4)
        body = data[pos + 8 : pos + 8 + size]
        if len(body) < size:
            raise FormatError("WEBP file is cut off")
        chunks.append((data[pos : pos + 4], body))
        pos += 8 + size + size % 2  # chunks are padded to an even size
    if not chunks:
        raise FormatError("WEBP file is damaged")
    return chunks, file_end


def build_webp(chunks: list[tuple[bytes, bytes]]) -> bytes:
    body = b"WEBP" + b"".join(
        kind + struct.pack("<I", len(chunk)) + chunk + b"\x00" * (len(chunk) % 2) for kind, chunk in chunks
    )
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _clean_webp(data: bytes, removed: list[str]) -> bytes:
    chunks, file_end = webp_chunks(data)
    kept: list[tuple[bytes, bytes]] = []
    exif_flag = 0
    for kind, body in chunks:
        if kind in WEBP_KEEP:
            kept.append((kind, body))
        elif kind == b"EXIF":
            # Some programs wrongly copy the JPEG header into this chunk.
            exif = _clean_exif(body.removeprefix(EXIF_HEADER), removed)
            if exif:
                kept.append((kind, exif))
                exif_flag = 0x08
        else:
            removed.append({b"XMP ": "XMP", b"C2PA": "Content Credentials"}.get(kind, "Other data"))
    # A single padding byte may legitimately be missing from the RIFF size.
    if data[file_end:].strip(b"\x00"):
        removed.append("Data after the image")
    if not removed:
        return data
    if kept and kept[0][0] == b"VP8X":  # the header has flags for EXIF (8) and XMP (4)
        header = kept[0][1]
        kept[0] = (b"VP8X", bytes([header[0] & ~0x0C | exif_flag]) + header[1:])
    return build_webp(kept)


# ----------------------------------------------------------------------- TIFF


class Tiff:
    """Minimal reader for the tag directories (IFDs) of a classic TIFF file."""

    def __init__(self, data: bytes) -> None:
        self.data = bytearray(data)
        self.order = "<" if data[:2] == b"II" else ">"

    def read(self, code: str, offset: int) -> int:
        return struct.unpack_from(self.order + code, self.data, offset)[0]

    def entries(self, ifd: int) -> Iterator[tuple[int, int]]:
        """Yield ``(tag, entry offset)`` for every tag in a directory."""
        for index in range(self.read("H", ifd)):
            entry = ifd + 2 + index * 12
            yield self.read("H", entry), entry

    def span(self, entry: int) -> tuple[int, int]:
        """Return where the value of a tag is stored, as ``(start, end)``."""
        size = TIFF_TYPE_SIZES.get(self.read("H", entry + 2), 1) * self.read("I", entry + 4)
        start = entry + 8 if size <= 4 else self.read("I", entry + 8)
        if start + size > len(self.data):
            raise FormatError("TIFF file is damaged or cut off")
        return start, start + size

    def numbers(self, entry: int) -> list[int]:
        """Return the value of a SHORT or LONG tag."""
        code, size = ("H", 2) if self.read("H", entry + 2) == 3 else ("I", 4)
        start, end = self.span(entry)
        return [self.read(code, offset) for offset in range(start, end - size + 1, size)]

    def value(self, entry: int) -> bytes:
        """Return the raw bytes of a tag."""
        start, end = self.span(entry)
        return bytes(self.data[start:end])

    def ifd_end(self, ifd: int) -> int:
        """Return the offset after a directory, including its link to the next one."""
        return ifd + 6 + self.read("H", ifd) * 12

    def append(self, block: bytes) -> int:
        """Add bytes at the end, at an even position as TIFF requires, and return where."""
        self.data += b"\x00" * (len(self.data) % 2)
        offset = len(self.data)
        self.data += block
        return offset

    def image_spans(self, ifd: int) -> Iterator[tuple[int, int]]:
        """Yield the byte ranges of the image data a directory refers to."""
        positions = dict(self.entries(ifd))
        for offsets_tag, sizes_tag in TIFF_IMAGE_DATA:
            if offsets_tag in positions and sizes_tag in positions:
                sizes = self.numbers(positions[sizes_tag])
                for start, size in zip(self.numbers(positions[offsets_tag]), sizes, strict=False):
                    yield start, start + size

    def used_spans(self) -> list[tuple[int, int]]:
        """Return every byte range that can be reached from the first directory."""
        used: list[tuple[int, int]] = []
        queue, seen = [self.read("I", 4)], set()
        while queue:
            ifd = queue.pop()
            if not ifd or ifd in seen:
                continue
            seen.add(ifd)
            end = self.ifd_end(ifd)
            used.append((ifd, end))
            for tag, entry in self.entries(ifd):
                used.append(self.span(entry))
                if tag in (TIFF_SUB_IFDS, TAG_EXIF_IFD, TAG_GPS_IFD, TAG_INTEROP_IFD):
                    queue.extend(self.numbers(entry))
            used.extend(self.image_spans(ifd))
            if end <= len(self.data):  # the link is sometimes missing at the end of EXIF
                queue.append(self.read("I", end - 4))
        return used


def _clean_tiff(data: bytes, removed: list[str]) -> bytes:
    """Drop tags in place, so no image data has to move, and blank out their old values."""
    tiff = Tiff(data)
    used: list[tuple[int, int]] = []  # byte ranges the image still needs
    unused: list[tuple[int, int]] = []  # byte ranges of removed values
    rewrites: list[tuple[int, list[bytes], int]] = []

    queue, seen = [tiff.read("I", 4)], set()
    while queue:
        ifd = queue.pop()
        if not ifd or ifd in seen:
            continue
        seen.add(ifd)
        kept: list[bytes] = []
        for tag, entry in tiff.entries(ifd):
            if tag in TIFF_NAMES:
                removed.append(TIFF_NAMES[tag])
                unused.append(tiff.span(entry))
                if tag in (TAG_EXIF_IFD, TAG_GPS_IFD):
                    unused.extend(_tiff_private_spans(tiff, entry, removed))
            else:
                kept.append(bytes(tiff.data[entry : entry + 12]))
                used.append(tiff.span(entry))
                if tag == TIFF_SUB_IFDS:
                    queue.extend(tiff.numbers(entry))
        used.extend(tiff.image_spans(ifd))
        count = len(list(tiff.entries(ifd)))
        next_ifd = tiff.read("I", ifd + 2 + count * 12)
        used.append((ifd, ifd + 6 + count * 12))
        rewrites.append((ifd, kept, count))
        queue.append(next_ifd)
    if not removed:
        return data

    # Values stored inside a directory entry disappear when it is rewritten below.
    inside = [(ifd, ifd + 6 + count * 12) for ifd, _, count in rewrites]
    unused = [(a, b) for a, b in unused if not any(start <= a and b <= end for start, end in inside)]
    _check_overlap(used, unused)
    for start, end in unused:
        tiff.data[start:end] = b"\x00" * (end - start)
    for ifd, kept, count in rewrites:
        next_ifd = tiff.data[ifd + 2 + count * 12 : ifd + 6 + count * 12]
        block = struct.pack(tiff.order + "H", len(kept)) + b"".join(kept) + next_ifd
        tiff.data[ifd : ifd + 6 + count * 12] = block.ljust(6 + count * 12, b"\x00")
    return bytes(tiff.data)


def _tiff_private_spans(tiff: Tiff, pointer: int, removed: list[str]) -> Iterator[tuple[int, int]]:
    """Yield the byte ranges of a whole EXIF or GPS directory and everything in it."""
    for ifd in tiff.numbers(pointer):
        for tag, entry in tiff.entries(ifd):
            yield tiff.span(entry)
            if tag == TAG_INTEROP_IFD:
                yield from _tiff_private_spans(tiff, entry, removed)
        yield ifd, ifd + 6 + tiff.read("H", ifd) * 12


def _check_overlap(used: list[tuple[int, int]], unused: list[tuple[int, int]]) -> None:
    """Refuse unusual files where metadata shares bytes with the image itself."""
    spans = sorted([(a, b, 0) for a, b in used if a < b] + [(a, b, 1) for a, b in unused if a < b])
    ends = [0, 0]
    for start, end, kind in spans:
        if start < ends[1 - kind]:
            raise FormatError("TIFF metadata overlaps the image data")
        ends[kind] = max(ends[kind], end)
