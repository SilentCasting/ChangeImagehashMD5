"""Read and write common metadata fields without re-encoding the image.

Values are written to XMP, which every supported format can hold, and also to
EXIF where possible, because some programs (Windows Explorer, for example)
prefer it. All other metadata stays in the file. Older copies of a changed
field (IPTC, PNG text) are dropped, so programs cannot show an outdated value.
"""

from __future__ import annotations

import io
import re
import struct
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from changeimagehash.formats import PNG_SIGNATURE, FormatError, detect_format, strip
from changeimagehash.metadata import (
    EXIF_HEADER,
    TAG_EXIF_IFD,
    Tiff,
    build_webp,
    gif_blocks,
    jpeg_segments,
    png_chunks,
    webp_chunks,
)

FIELDS = ("title", "description", "author", "copyright", "keywords", "date")

XMP_JPEG_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
XMP_PNG_KEYWORD = b"XML:com.adobe.xmp"
XMP_GIF_HEADER = b"\x21\xff\x0bXMP DataXMP"
# Ends the block chain no matter where a GIF reader lands inside the XMP text.
XMP_GIF_TRAILER = b"\x01" + bytes(range(255, -1, -1)) + b"\x00"

NS_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
NS_DC = "{http://purl.org/dc/elements/1.1/}"
NS_PHOTOSHOP = "{http://ns.adobe.com/photoshop/1.0/}"
NS_EXIF = "{http://ns.adobe.com/exif/1.0/}"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
NAMESPACES = {
    "x": "adobe:ns:meta/",
    "rdf": NS_RDF[1:-1],
    "dc": NS_DC[1:-1],
    "photoshop": NS_PHOTOSHOP[1:-1],
}
# Field -> (XMP property, kind of list it is stored in).
XMP_LISTS = {
    "title": (NS_DC + "title", "Alt"),
    "description": (NS_DC + "description", "Alt"),
    "author": (NS_DC + "creator", "Seq"),
    "copyright": (NS_DC + "rights", "Alt"),
    "keywords": (NS_DC + "subject", "Bag"),
}
XMP_DATES = (NS_PHOTOSHOP + "DateCreated", NS_EXIF + "DateTimeOriginal")

# Field -> EXIF tags. The XP tags come from Windows and hold UTF-16 text.
EXIF_TEXT = {"description": 270, "author": 315, "copyright": 33432}
EXIF_XP = {"title": 40091, "author": 40093, "keywords": 40094}
TAG_XMP = 700
TAG_EXIF_VERSION = 36864
TAG_DATE_ORIGINAL = 36867
# Fractions of a second and time zone of the old date.
TAGS_DATE_DETAILS = (36881, 37521)

IPTC_DATASETS = {
    "title": (5,),
    "description": (120,),
    "author": (80,),
    "copyright": (116,),
    "keywords": (25,),
    "date": (55, 60),
}
PNG_KEYWORDS = {
    "title": b"Title",
    "description": b"Description",
    "author": b"Author",
    "copyright": b"Copyright",
    "date": b"Creation Time",
}


@dataclass
class _Container:
    """Metadata blocks of one image and a way to put changed ones back."""

    exif: bytes | None
    xmp: bytes | None
    # (new EXIF, new XMP, changed fields) -> new file
    rebuild: Callable[[bytes | None, bytes, Collection[str]], bytes]
    legacy: dict[str, str] = field(default_factory=dict)  # values found in IPTC or PNG text
    has_exif: bool = True


def split_keywords(text: str) -> list[str]:
    return list(dict.fromkeys(word.strip() for word in re.split(r"[,;\n]", text) if word.strip()))


def _parse_date(text: str) -> tuple[datetime, bool]:
    """Return the date and whether a time was given."""
    text = text.strip().replace("T", " ")
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern), "%H" in pattern
        except ValueError:
            continue
    raise ValueError("date must look like 2026-12-31 or 2026-12-31 18:30")


def check_values(values: Mapping[str, str]) -> dict[str, str]:
    """Validate and tidy up field values; empty ones are left out."""
    result = {}
    for name, value in values.items():
        if name not in FIELDS:
            raise ValueError(f"unknown field {name!r}, use one of: {', '.join(FIELDS)}")
        value = value.replace("\r\n", "\n").strip()
        if re.search("[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]", value):
            raise ValueError(f"{name} contains characters that cannot be saved")
        if name == "keywords":
            value = ", ".join(split_keywords(value))
        elif name == "date" and value:
            moment, has_time = _parse_date(value)
            value = moment.strftime("%Y-%m-%d %H:%M:%S" if has_time else "%Y-%m-%d")
        if value:
            result[name] = value
    return result


def read_tags(data: bytes) -> dict[str, str]:
    """Return the fields that have a value."""
    container = open_container(data)
    found = dict(container.legacy)
    if container.exif:
        found.update(_read_exif(container.exif))
    if container.xmp:
        found.update(_read_xmp(container.xmp))
    return {name: found[name] for name in FIELDS if found.get(name)}


def write_tags(data: bytes, values: Mapping[str, str]) -> bytes:
    """Return ``data`` with the given fields set; fields that are not given stay as they are."""
    values = check_values(values)
    if not values:
        raise ValueError("no metadata values given")
    # The hash marker describes the file before this change, so it has to go.
    original = strip(data)
    container = open_container(data if original is None else original)
    exif = _write_exif(container.exif, values) if container.has_exif else None
    return container.rebuild(exif, _write_xmp(container.xmp, values), values)


def open_container(data: bytes) -> _Container:
    """Find the metadata blocks of an image."""
    openers = {"jpeg": _open_jpeg, "png": _open_png, "webp": _open_webp, "gif": _open_gif, "tiff": _open_tiff}
    kind = detect_format(data)
    if kind not in openers:
        raise FormatError(f"{'BMP files' if kind == 'bmp' else 'files of this type'} cannot hold metadata")
    try:
        return openers[kind](data)
    except (struct.error, IndexError) as exc:
        raise FormatError(f"{kind.upper()} file is damaged or cut off") from exc


# ------------------------------------------------------------------------ XMP


def parse_xmp(packet: bytes) -> ET.Element:
    """Parse an XMP packet; raises ``FormatError`` if it is damaged."""
    if b"<!DOCTYPE" in packet or b"<!ENTITY" in packet:
        raise FormatError("the existing XMP metadata is not valid, remove the metadata first")
    try:
        events = ET.iterparse(io.BytesIO(packet.strip(b"\x00 \r\n\t")), events=("start-ns", "end"))
        for event, value in events:
            if event == "start-ns" and value[0]:
                try:
                    ET.register_namespace(*value)  # keep the prefixes other programs used
                except ValueError:
                    pass  # ns0, ns1, ... are reserved; ElementTree picks a new prefix
        root = events.root
    except ET.ParseError as exc:
        raise FormatError("the existing XMP metadata is damaged, remove the metadata first") from exc
    if root.tag != NS_RDF + "RDF" and root.find(NS_RDF + "RDF") is None:
        raise FormatError("the existing XMP metadata is not valid, remove the metadata first")
    return root


def _descriptions(root: ET.Element) -> list[ET.Element]:
    rdf = root if root.tag == NS_RDF + "RDF" else root.find(NS_RDF + "RDF")
    return rdf.findall(NS_RDF + "Description")


def _read_xmp(packet: bytes) -> dict[str, str]:
    try:
        descriptions = _descriptions(parse_xmp(packet))
    except FormatError:
        return {}  # nothing readable; writing reports the problem
    found = {}
    for description in descriptions:
        for name, (tag, _) in XMP_LISTS.items():
            element = description.find(tag)
            if element is not None:
                items = [item.text or "" for item in element.iter(NS_RDF + "li")]
                separator = ", " if name == "keywords" else "; "
                # An "Alt" list holds translations of one text; the first is the default.
                text = separator.join(items) if name in ("keywords", "author") else "".join(items[:1])
                found[name] = (text or (element.text or "")).strip()
        for tag in reversed(XMP_DATES):
            text = description.get(tag) or description.findtext(tag)
            if text:
                found["date"] = text.strip().replace("T", " ")
    return found


def _write_xmp(packet: bytes | None, values: Mapping[str, str]) -> bytes:
    for prefix, uri in NAMESPACES.items():
        ET.register_namespace(prefix, uri)
    if packet:
        root = parse_xmp(packet)
    else:
        root = ET.Element("{adobe:ns:meta/}xmpmeta")
        ET.SubElement(root, NS_RDF + "RDF")
    descriptions = _descriptions(root)
    if not descriptions:
        rdf = root if root.tag == NS_RDF + "RDF" else root.find(NS_RDF + "RDF")
        descriptions = [ET.SubElement(rdf, NS_RDF + "Description", {NS_RDF + "about": ""})]

    for name, value in values.items():
        tags = XMP_DATES if name == "date" else (XMP_LISTS[name][0],)
        for description in descriptions:
            for tag in tags:
                description.attrib.pop(tag, None)
                for element in description.findall(tag):
                    description.remove(element)
        element = ET.SubElement(descriptions[0], tags[0])
        if name == "date":
            element.text = value.replace(" ", "T")
            continue
        kind = XMP_LISTS[name][1]
        items = ET.SubElement(element, NS_RDF + kind)
        for text in split_keywords(value) if name == "keywords" else [value]:
            item = ET.SubElement(items, NS_RDF + "li", {XML_LANG: "x-default"} if kind == "Alt" else {})
            item.text = text

    text = ET.tostring(root, encoding="unicode")
    start = '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    return f'{start}\n{text}\n<?xpacket end="w"?>'.encode()


# ----------------------------------------------------------------------- EXIF


def _read_exif(exif: bytes) -> dict[str, str]:
    found = {}
    try:
        tiff = Tiff(exif)
        entries = dict(tiff.entries(tiff.read("I", 4)))
        for name, tag in EXIF_TEXT.items():
            if tag in entries:
                raw = tiff.value(entries[tag]).split(b"\x00")[0]
                try:
                    found[name] = raw.decode("utf-8")
                except UnicodeDecodeError:
                    found[name] = raw.decode("latin-1")
        for name, tag in EXIF_XP.items():
            if tag in entries:
                text = tiff.value(entries[tag]).decode("utf-16-le", "replace").split("\x00")[0]
                found[name] = ", ".join(split_keywords(text)) if name == "keywords" else text
        if TAG_EXIF_IFD in entries:
            details = dict(tiff.entries(tiff.numbers(entries[TAG_EXIF_IFD])[0]))
            if TAG_DATE_ORIGINAL in details:
                text = tiff.value(details[TAG_DATE_ORIGINAL]).decode("latin-1").strip("\x00 ")
                if re.match(r"\d{4}:\d\d:\d\d", text) and not text.startswith("0000"):
                    found["date"] = text[:10].replace(":", "-") + text[10:]
    except (KeyError, IndexError, struct.error, FormatError):
        pass  # damaged EXIF: show what could be read
    return {name: text.strip() for name, text in found.items() if text.strip()}


def _write_exif(exif: bytes | None, values: Mapping[str, str]) -> bytes:
    """Set the fields in an EXIF block, or in a whole TIFF file, which has the same structure."""
    main: dict[int, tuple[int, bytes]] = {}  # tag -> (type, value)
    for name, tag in EXIF_TEXT.items():
        if name in values:
            main[tag] = (2, values[name].encode() + b"\x00")
    for name, tag in EXIF_XP.items():
        if name in values:
            text = ";".join(split_keywords(values[name])) if name == "keywords" else values[name]
            main[tag] = (1, (text + "\x00").encode("utf-16-le"))

    details = {}
    if "date" in values:
        moment, _ = _parse_date(values["date"])
        details[TAG_DATE_ORIGINAL] = (2, moment.strftime("%Y:%m:%d %H:%M:%S").encode() + b"\x00")

    tiff = Tiff(exif or b"II*\x00" + struct.pack("<IHI", 8, 0, 0))
    try:
        return _update_tiff(tiff, main, details)
    except (struct.error, IndexError, FormatError) as exc:
        raise FormatError("the existing EXIF metadata is damaged, remove the metadata first") from exc


def _update_tiff(
    tiff: Tiff, main: dict[int, tuple[int, bytes]], details: dict[int, tuple[int, bytes]]
) -> bytes:
    """Write new tag directories at the end, so nothing that exists has to move.

    Camera makers store private data with absolute positions, which would
    break if the block was simply rebuilt.
    """
    main = dict(main)
    outdated: list[tuple[int, int]] = []
    old_ifd = tiff.read("I", 4)
    if details:
        entries = dict(tiff.entries(old_ifd))
        old = tiff.numbers(entries[TAG_EXIF_IFD])[0] if TAG_EXIF_IFD in entries else 0
        if not old:
            details = {TAG_EXIF_VERSION: (7, b"0232"), **details}
        offset = _append_ifd(tiff, old, details, TAGS_DATE_DETAILS, outdated)
        main[TAG_EXIF_IFD] = (4, struct.pack(tiff.order + "I", offset))
    offset = _append_ifd(tiff, old_ifd, main, (), outdated)
    tiff.data[4:8] = struct.pack(tiff.order + "I", offset)

    # Blank out the old values, so for example a replaced author name does not stay in the file.
    used = tiff.used_spans()
    for start, end in outdated:
        if not any(start < used_end and used_start < end for used_start, used_end in used):
            tiff.data[start:end] = b"\x00" * (end - start)
    return bytes(tiff.data)


def _append_ifd(
    tiff: Tiff,
    old_ifd: int,
    changes: dict[int, tuple[int, bytes]],
    drop: Collection[int],
    outdated: list[tuple[int, int]],
) -> int:
    """Append a copy of a tag directory with ``changes`` applied and return its offset."""
    entries: dict[int, bytes] = {}
    next_ifd = b"\x00" * 4
    if old_ifd:
        for tag, entry in tiff.entries(old_ifd):
            if tag in changes or tag in drop:
                outdated.append(tiff.span(entry))
            else:
                entries[tag] = bytes(tiff.data[entry : entry + 12])
        end = tiff.ifd_end(old_ifd)
        next_ifd = bytes(tiff.data[end - 4 : end])
        outdated.append((old_ifd, end))
    if len(next_ifd) < 4:
        next_ifd = b"\x00" * 4

    for tag, (kind, value) in changes.items():
        count = len(value) // (4 if kind == 4 else 1)
        if len(value) <= 4:
            stored = value.ljust(4, b"\x00")
        else:
            stored = struct.pack(tiff.order + "I", tiff.append(value))
        entries[tag] = struct.pack(tiff.order + "HHI", tag, kind, count) + stored
    table = b"".join(entries[tag] for tag in sorted(entries))
    return tiff.append(struct.pack(tiff.order + "H", len(entries)) + table + next_ifd)


# ----------------------------------------------------------------------- JPEG


def _open_jpeg(data: bytes) -> _Container:
    exif = xmp = None
    legacy: dict[str, str] = {}
    front: list[bytes] = []  # JFIF header, which has to stay first
    rest: list[tuple[int, bytes]] = []
    end, extra = 2, 0
    for marker, start, stop in jpeg_segments(data):
        if marker == 0xDA:
            break
        end = stop
        segment = data[start:stop]
        body = segment[4:]
        if marker == 0xE1 and body.startswith(EXIF_HEADER) and exif is None:
            exif = body[len(EXIF_HEADER) :]
        elif marker == 0xE1 and body.startswith(XMP_JPEG_HEADER) and xmp is None:
            xmp = body[len(XMP_JPEG_HEADER) :]
        elif marker == 0xE0 and not rest:
            front.append(segment)
        else:
            if marker == 0xE2 and body.startswith(b"MPF\x00"):
                extra = start
            if marker == 0xED:
                legacy.update(_edit_iptc(segment, ())[1])
            rest.append((marker, segment))

    def rebuild(new_exif: bytes | None, new_xmp: bytes, changed: Collection[str]) -> bytes:
        out = [b"\xff\xd8", *front]
        for body in (EXIF_HEADER + (new_exif or b""), XMP_JPEG_HEADER + new_xmp):
            if len(body) > 65533:
                raise FormatError("the metadata does not fit into a JPEG file")
            out.append(b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body)
        out.extend(_edit_iptc(segment, changed)[0] if marker == 0xED else segment for marker, segment in rest)
        out.append(data[end:])
        result = b"".join(out)
        # The extra images of some phone photos are found by their distance from this
        # block, so everything after it must stay exactly as it was.
        if extra and not result.endswith(data[extra:]):
            raise FormatError(
                "this photo holds extra images that would be damaged, remove the metadata first"
            )
        return result

    return _Container(exif, xmp, rebuild, legacy)


def _edit_iptc(segment: bytes, changed: Collection[str]) -> tuple[bytes, dict[str, str]]:
    """Drop changed fields from the IPTC data of a Photoshop segment; also return all its fields."""
    header = b"Photoshop 3.0\x00"
    if not segment.startswith(header, 4):
        return segment, {}
    pos = 4 + len(header)
    out, found = [header], {}
    while segment.startswith(b"8BIM", pos):
        # Resource: "8BIM", id, name padded to an even size, data size, data padded to an even size.
        name_size = segment[pos + 6] + 1
        size_at = pos + 6 + name_size + name_size % 2
        (size,) = struct.unpack_from(">I", segment, size_at)
        start, stop = size_at + 4, size_at + 4 + size
        if stop > len(segment):
            return segment, found  # continues in another segment: leave it alone
        kind = segment[pos + 4 : pos + 6]
        if kind == b"\x04\x04":
            records, found = _edit_iptc_records(segment[start:stop], changed)
            padding = b"\x00" * (len(records) % 2)
            out.append(segment[pos:size_at] + struct.pack(">I", len(records)) + records + padding)
        elif not (changed and kind == b"\x04\x25"):  # checksum of the old IPTC data
            out.append(segment[pos : stop + size % 2])
        pos = stop + size % 2
    if not changed:
        return segment, found
    body = b"".join(out) + segment[pos:]
    return segment[:2] + struct.pack(">H", len(body) + 2) + body, found


def _edit_iptc_records(data: bytes, changed: Collection[str]) -> tuple[bytes, dict[str, str]]:
    encoding = "utf-8" if b"\x1c\x01\x5a\x00\x03\x1b%G" in data else "latin-1"
    out, found, pos = [], {}, 0
    names = {dataset: name for name, datasets in IPTC_DATASETS.items() for dataset in datasets}
    while pos + 5 <= len(data) and data[pos] == 0x1C and data[pos + 3] < 0x80:
        (size,) = struct.unpack_from(">H", data, pos + 3)
        end = pos + 5 + size
        name = names.get(data[pos + 2]) if data[pos + 1] == 2 else None
        text = data[pos + 5 : end].decode(encoding, "replace").strip()
        if name == "date":
            if data[pos + 2] == 55 and re.fullmatch(r"\d{8}", text):
                found[name] = f"{text[:4]}-{text[4:6]}-{text[6:]}"
        elif name:
            found[name] = f"{found[name]}, {text}" if name in found else text
        if name not in changed:
            out.append(data[pos:end])
        pos = end
    return b"".join(out) + data[pos:], found


# ------------------------------------------------------------------------ PNG


def _open_png(data: bytes) -> _Container:
    exif = xmp = None
    legacy: dict[str, str] = {}
    chunks: list[tuple[str | None, bytes]] = []  # (field stored in a text chunk, chunk)
    names = {keyword: name for name, keyword in PNG_KEYWORDS.items()}
    end = 0
    for kind, start, stop in png_chunks(data):
        end = stop
        body = data[start + 8 : stop - 4]
        keyword, _, rest = body.partition(b"\x00")
        name = names.get(keyword) if kind in (b"tEXt", b"zTXt", b"iTXt") else None
        if kind == b"eXIf":
            exif = body
        elif kind == b"iTXt" and keyword == XMP_PNG_KEYWORD:
            xmp = png_text(kind, rest)
        else:
            text = png_text(kind, rest) if name and name != "date" else None
            if text:
                legacy[name] = text.decode("utf-8", "replace").strip()
            chunks.append((name, data[start:stop]))

    def rebuild(new_exif: bytes | None, new_xmp: bytes, changed: Collection[str]) -> bytes:
        kept = [chunk for name, chunk in chunks if name not in changed]
        added = [
            _png_chunk(b"eXIf", new_exif or b""),
            # Keyword, no compression, no language, no translated keyword, text.
            _png_chunk(b"iTXt", XMP_PNG_KEYWORD + b"\x00" * 5 + new_xmp),
        ]
        return PNG_SIGNATURE + b"".join([kept[0], *added, *kept[1:]]) + data[end:]

    return _Container(exif, xmp, rebuild, legacy)


def _png_chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png_text(kind: bytes, rest: bytes) -> bytes | None:
    """Return the text of a chunk as UTF-8; ``rest`` is what follows the keyword."""
    compressed = kind == b"zTXt"
    if kind == b"iTXt":
        compressed = rest[0] == 1
        rest = rest[2:].split(b"\x00", 2)[2]
    elif compressed:
        rest = rest[1:]
    if compressed:
        try:
            # Limit the size, so a tiny chunk cannot unpack into gigabytes.
            rest = zlib.decompressobj().decompress(rest, 16 * 1024 * 1024)
        except zlib.error:
            return None
    return rest if kind == b"iTXt" else rest.decode("latin-1").encode()


# ----------------------------------------------------------------------- WEBP


def _open_webp(data: bytes) -> _Container:
    chunks, file_end = webp_chunks(data)
    blocks = dict(chunks)
    exif = blocks.get(b"EXIF")

    def rebuild(new_exif: bytes | None, new_xmp: bytes, _changed: Collection[str]) -> bytes:
        kept = [(kind, body) for kind, body in chunks if kind not in (b"EXIF", b"XMP ")]
        if kept[0][0] != b"VP8X":
            kept.insert(0, (b"VP8X", _webp_header(*kept[0])))
        header = kept[0][1]
        kept[0] = (b"VP8X", bytes([header[0] | 0x0C]) + header[1:])  # flags for EXIF and XMP
        return build_webp([*kept, (b"EXIF", new_exif or b""), (b"XMP ", new_xmp)]) + data[file_end:]

    return _Container(exif.removeprefix(EXIF_HEADER) if exif else None, blocks.get(b"XMP "), rebuild)


def _webp_header(kind: bytes, image: bytes) -> bytes:
    """Build the extended header, which simple WEBP files lack, from the image itself."""
    if kind == b"VP8 " and image[3:6] == b"\x9d\x01\x2a":
        width, height = (size & 0x3FFF for size in struct.unpack_from("<HH", image, 6))
        alpha = False
    elif kind == b"VP8L" and image[0] == 0x2F:
        (bits,) = struct.unpack_from("<I", image, 1)
        width, height, alpha = (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1, bool(bits >> 28 & 1)
    else:
        raise FormatError("WEBP file is damaged")
    size = (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    return struct.pack("<I", 0x10 if alpha else 0) + size


# ------------------------------------------------------------------------ GIF


def _open_gif(data: bytes) -> _Container:
    xmp = None
    end = 0
    parts: list[bytes] = []
    first = None
    for kind, start, stop in gif_blocks(data):
        first = start if first is None else first
        end = stop
        block = data[start:stop]
        if block.startswith(XMP_GIF_HEADER):
            xmp = block[len(XMP_GIF_HEADER) :].removesuffix(XMP_GIF_TRAILER)
        elif kind != 0x3B:
            parts.append(block)

    def rebuild(_exif: bytes | None, new_xmp: bytes, _changed: Collection[str]) -> bytes:
        # Extensions need GIF89a, a strict superset of GIF87a.
        block = XMP_GIF_HEADER + new_xmp + XMP_GIF_TRAILER
        return b"GIF89a" + data[6:first] + b"".join(parts) + block + b"\x3b" + data[end:]

    return _Container(None, xmp, rebuild, has_exif=False)


# ----------------------------------------------------------------------- TIFF


def _open_tiff(data: bytes) -> _Container:
    tiff = Tiff(data)
    entries = dict(tiff.entries(tiff.read("I", 4)))
    xmp = tiff.value(entries[TAG_XMP]) if TAG_XMP in entries else None

    def rebuild(new_file: bytes | None, new_xmp: bytes, _changed: Collection[str]) -> bytes:
        # The whole file is one EXIF-like structure that already has the other tags set.
        return _update_tiff(Tiff(new_file or data), {TAG_XMP: (1, new_xmp)}, {})

    return _Container(data, xmp, rebuild)
