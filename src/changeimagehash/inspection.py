"""Look for signs that an image was made by AI, edited, or sent through a messenger.

Only the file name, metadata and file structure are examined, never the
picture itself, and nothing leaves the computer. The result is a list of
clues, not proof: metadata is easy to remove or fake, so finding nothing
does not mean that an image is original.
"""

from __future__ import annotations

import os
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from changeimagehash.formats import FormatError, detect_format, strip
from changeimagehash.metadata import (
    TAG_EXIF_IFD,
    Tiff,
    jpeg_segments,
    png_chunks,
    webp_chunks,
)
from changeimagehash.tags import open_container, parse_xmp, png_text

AI, EDITED, MESSENGER = "ai", "edited", "messenger"
CATEGORIES = {AI: "AI-generated", EDITED: "Edited", MESSENGER: "Messenger or social network"}

# strong: a mark that says so directly; possible: typical, but there may be another
# reason; weak: also common for files that have nothing to do with it.
STRENGTHS = ("strong", "possible", "weak")
NO_SIGNS = "no signs found"

# Names are only searched for in fields that say which program made the file.
AI_TOOLS = re.compile(
    r"\b(midjourney|dall[-·\s]?e|stable[ -]?diffusion|novelai|comfyui|invokeai|adobe firefly|ideogram"
    r"|leonardo\.ai|fooocus|automatic1111|bing image creator|chatgpt|openai|gpt-4o"
    r"|made with google ai|edited with google ai)\b",
    re.IGNORECASE,
)
EDITORS = re.compile(
    r"\b(photoshop|lightroom|camera raw|gimp|affinity photo|affinity designer|paint\.net|canva|snapseed"
    r"|picsart|pixelmator|capture one|luminar|facetune|krita|photopea|illustrator|coreldraw|corel paintshop"
    r"|darktable|rawtherapee|photoscape|polarr|meitu|remini|vsco|picasa|figma|inkscape"
    r"|windows photo editor)\b",
    re.IGNORECASE,
)
# Settings that Stable Diffusion programs save as text, for example "Steps: 20, Sampler: Euler a".
AI_SETTINGS = re.compile(r"\bSteps: \d+.*\b(Sampler|CFG scale|Seed): ", re.DOTALL)
AI_PNG_FIELDS = frozenset(
    ("invokeai_metadata", "invokeai_graph", "sd-metadata", "dream", "fooocus_scheme", "generation_data")
)
# Label that services in China have to add: {"AIGC": {"Label": "1", ...}}
AIGC_LABEL = re.compile(r'"?AIGC"?\s*[:=]\s*[{"].*Label|^\s*\{.*"?Label"?\s*:.*ContentProducer', re.DOTALL)

# Standard terms for how a picture was made (IPTC "digital source type").
SOURCE_TYPE = re.compile(rb"digitalsourcetype/(\w+)", re.IGNORECASE)
SOURCE_TYPES = {
    "trainedalgorithmicmedia": (AI, "strong", "marked as created by AI"),
    "compositewithtrainedalgorithmicmedia": (AI, "strong", "marked as partly created or edited by AI"),
    "compositesynthetic": (AI, "possible", "marked as containing synthetic elements"),
    "algorithmicallyenhanced": (EDITED, "strong", "marked as enhanced by software"),
    "humanedits": (EDITED, "strong", "marked as edited by a person"),
    "minorhumanedits": (EDITED, "strong", "marked as edited by a person"),
}

FILE_NAMES = (
    (r"photo_\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d|telegram-cloud-photo", "Telegram"),
    (r"IMG-\d{8}-WA\d{4}|WhatsApp Image \d{4}-", "WhatsApp"),
    (r"signal-\d{4}-\d\d-\d\d-", "Signal"),
    (r"viber_image_\d|(IMG|image)-[-\w]*[0-9a-f]{16,}-V\b", "Viber"),
    (r"received_\d{10,}", "Facebook Messenger"),
    (r"FB_IMG_\d{10,}", "Facebook"),
    (r"mmexport\d{10,}|wx_camera_\d{10,}|微信图片_\d", "WeChat"),
)
# Longest side in pixels after the default compression of each messenger.
MESSENGER_SIZES = {1280: "Telegram", 2560: "Telegram", 1600: "WhatsApp"}

TAG_SOFTWARE = 305
TAG_USER_COMMENT = 37510
EXIF_TEXT_TAGS = (270, 271, 272, TAG_SOFTWARE, 315)
TAG_C2PA = 52545
TAG_LAYERS = 37724


@dataclass(frozen=True)
class Finding:
    category: str
    strength: str
    detail: str


@dataclass(frozen=True)
class Inspection:
    """Everything that was found in one file."""

    findings: list[Finding]
    notes: list[str]

    def verdict(self, category: str) -> str:
        """Return the strongest sign of a category, or that there is none."""
        found = {finding.strength for finding in self.findings if finding.category == category}
        return next((strength for strength in STRENGTHS if strength in found), NO_SIGNS)

    def to_dict(self) -> dict[str, object]:
        return {
            "verdicts": {category: self.verdict(category) for category in CATEGORIES},
            "findings": [vars(finding) for finding in self.findings],
            "notes": self.notes,
        }

    def to_text(self) -> str:
        lines = []
        for category, title in CATEGORIES.items():
            lines.append(f"{title}: {self.verdict(category)}")
            lines += [f"  - {f.detail} ({f.strength})" for f in self.findings if f.category == category]
        return "\n".join(lines + [f"Note: {note}" for note in self.notes])


@dataclass
class _Evidence:
    """Raw material collected from a file, independent of its format."""

    exif: dict[int, str] = field(default_factory=dict)
    xmp: list[tuple[str, str]] = field(default_factory=list)  # (property, value)
    texts: dict[str, str] = field(default_factory=dict)  # PNG text fields
    c2pa: bytes = b""
    iptc: bytes = b""
    save_for_web: bool = False
    photoshop_layers: bool = False
    longest_side: int = 0
    has_metadata: bool = False


def inspect_image(path: str | os.PathLike[str]) -> Inspection:
    """Check one image; raises ``FormatError`` if it is not an image or is damaged."""
    path = Path(path)
    data = path.read_bytes()
    kind = detect_format(data)
    if kind == "other":
        raise FormatError("this file type cannot be inspected")
    try:
        evidence = _collect(data, kind)
    except (struct.error, IndexError) as exc:
        raise FormatError(f"{kind.upper()} file is damaged or cut off") from exc

    findings = [*_check_ai(evidence), *_check_edited(evidence), *_check_messenger(evidence, kind, path.name)]
    findings = list(dict.fromkeys(findings))
    findings.sort(key=lambda finding: STRENGTHS.index(finding.strength))

    notes = []
    if strip(data) is not None:
        notes.append("the hash of this file was changed by this app")
    if not evidence.has_metadata:
        notes.append("there is almost no metadata to check; it may have been removed")
    if evidence.c2pa:
        notes.append("the signature of the Content Credentials was not verified")
    return Inspection(findings, notes)


# ----------------------------------------------------------------- collecting


def _collect(data: bytes, kind: str) -> _Evidence:
    evidence = _Evidence()
    if kind == "bmp":
        return evidence
    container = open_container(data)
    if container.exif:
        evidence.exif = _exif_texts(container.exif)
        # A TIFF file always has tags, so only descriptive ones count as metadata.
        evidence.has_metadata = kind != "tiff" or bool(evidence.exif)
    if container.xmp:
        evidence.has_metadata = True
        try:
            for element in parse_xmp(container.xmp).iter():
                values = [(element.tag, element.text or ""), *element.attrib.items()]
                evidence.xmp += [(name.rpartition("}")[2], text) for name, text in values if text.strip()]
        except FormatError:
            pass  # damaged XMP: the other sources can still tell something

    if kind == "jpeg":
        _collect_jpeg(data, evidence)
    elif kind == "png":
        for chunk, start, end in png_chunks(data):
            body = data[start + 8 : end - 4]
            if chunk in (b"tEXt", b"zTXt", b"iTXt"):
                keyword, _, rest = body.partition(b"\x00")
                text = png_text(chunk, rest)
                if text and not keyword.startswith(b"XML:"):
                    evidence.texts[keyword.decode("latin-1")] = text.decode("utf-8", "replace")
            elif chunk == b"caBX":
                evidence.c2pa += body
        evidence.has_metadata = evidence.has_metadata or bool(evidence.texts)
    elif kind == "webp":
        evidence.c2pa = b"".join(body for chunk, body in webp_chunks(data)[0] if chunk == b"C2PA")
    elif kind == "tiff":
        tiff = Tiff(data)
        entries = dict(tiff.entries(tiff.read("I", 4)))
        evidence.photoshop_layers = TAG_LAYERS in entries
        if TAG_C2PA in entries:
            evidence.c2pa = tiff.value(entries[TAG_C2PA])
    evidence.has_metadata = evidence.has_metadata or bool(evidence.c2pa)
    return evidence


def _collect_jpeg(data: bytes, evidence: _Evidence) -> None:
    for marker, start, end in jpeg_segments(data):
        body = data[start + 4 : end]
        if marker == 0xDA:
            break
        if marker == 0xEB and body.startswith(b"JP"):
            # Long data is split: "JP", box number (2), part number (4), then a box
            # header (8) that is repeated in every part.
            evidence.c2pa += body[8:] if body[4:8] == b"\x00\x00\x00\x01" else body[16:]
        elif marker == 0xED:
            evidence.iptc += body
            evidence.has_metadata = True
        elif marker == 0xEC and body.startswith(b"Ducky"):
            evidence.save_for_web = True
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # frame header
            evidence.longest_side = max(struct.unpack_from(">HH", body, 1))
    if b"c2pa" not in evidence.c2pa:
        evidence.c2pa = b""  # some other use of the same kind of segment


def _exif_texts(exif: bytes) -> dict[int, str]:
    found = {}
    try:
        tiff = Tiff(exif)
        entries = dict(tiff.entries(tiff.read("I", 4)))
        for tag in EXIF_TEXT_TAGS:
            if tag in entries:
                found[tag] = tiff.value(entries[tag]).split(b"\x00")[0].decode("utf-8", "replace").strip()
        if TAG_EXIF_IFD in entries:
            details = dict(tiff.entries(tiff.numbers(entries[TAG_EXIF_IFD])[0]))
            if TAG_USER_COMMENT in details:
                found[TAG_USER_COMMENT] = _user_comment(tiff.value(details[TAG_USER_COMMENT]))
    except (IndexError, struct.error, FormatError):
        pass  # damaged EXIF: use what could be read
    return {tag: text for tag, text in found.items() if text}


def _user_comment(raw: bytes) -> str:
    """Decode an EXIF comment, which starts with 8 bytes that name its encoding."""
    text = raw[8:]
    if raw.startswith(b"UNICODE"):
        # The byte order is not defined; Latin text shows it by where its zero bytes are.
        big_endian = text[::2].count(0) > text[1::2].count(0)
        return text.decode("utf-16-be" if big_endian else "utf-16-le", "replace").strip("\x00 ")
    return text.decode("utf-8", "replace").strip("\x00 ")


# ------------------------------------------------------------------- checking


def _program_names(evidence: _Evidence) -> Iterator[tuple[str, str]]:
    """Yield ``(where, text)`` of every field that names the program that wrote the file."""
    yield "EXIF", evidence.exif.get(TAG_SOFTWARE, "")
    for name, text in evidence.xmp:
        if name in ("CreatorTool", "softwareAgent", "Credit"):
            yield "XMP", text
    for name, text in evidence.texts.items():
        if name.lower() in ("software", "source"):
            yield "PNG text", text


def _source_types(evidence: _Evidence) -> Iterator[Finding]:
    xmp = " ".join(text for _, text in evidence.xmp).encode("utf-8", "replace")
    for where, raw in (("Content Credentials", evidence.c2pa), ("XMP", xmp)):
        for name in SOURCE_TYPE.findall(raw):
            if name.lower().decode() in SOURCE_TYPES:
                category, strength, detail = SOURCE_TYPES[name.lower().decode()]
                yield Finding(category, strength, f"{where}: {detail}")


def _check_ai(evidence: _Evidence) -> Iterator[Finding]:
    yield from (finding for finding in _source_types(evidence) if finding.category == AI)
    for where, text in _program_names(evidence):
        match = AI_TOOLS.search(text)
        if match:
            yield Finding(AI, "strong", f"{where} names an AI tool: {match.group()}")

    # A description can mention a tool for any reason, so this counts less.
    described = [evidence.exif.get(270, ""), *(t for n, t in evidence.texts.items() if n == "Description")]
    for text in described:
        match = AI_TOOLS.search(text)
        if match or re.search(r"\bJob ID: [0-9a-f]{8}-", text):
            yield Finding(
                AI, "possible", f"the description mentions {match.group() if match else 'an AI job'}"
            )

    for name, text in evidence.texts.items():
        is_workflow = name in ("prompt", "workflow") and ('"class_type"' in text or '"nodes"' in text)
        is_novelai = name == "Comment" and '"sampler"' in text and '"steps"' in text
        if is_workflow or is_novelai or name.lower() in AI_PNG_FIELDS or AI_SETTINGS.search(text):
            yield Finding(AI, "strong", f"PNG text “{name[:40]}” holds AI generation settings")

    # Programs without PNG text put the same settings into EXIF.
    for text in evidence.exif.values():
        if AI_SETTINGS.search(text) or re.match(r'(prompt|workflow):\s*\{"', text):
            yield Finding(AI, "strong", "EXIF holds AI generation settings")
    labels = [*evidence.exif.values(), *evidence.texts.values()]
    labels += [f"{name}: {text}" for name, text in evidence.xmp if name == "AIGC"]
    if any("AIGC" in text and AIGC_LABEL.search(text) for text in labels):
        yield Finding(AI, "strong", "carries an AIGC label for AI content")


def _check_edited(evidence: _Evidence) -> Iterator[Finding]:
    yield from (finding for finding in _source_types(evidence) if finding.category == EDITED)
    for where, text in _program_names(evidence):
        match = EDITORS.search(text)
        if match:
            yield Finding(EDITED, "strong", f"{where} names an editor: {match.group()}")
    match = EDITORS.search(evidence.c2pa.decode("latin-1"))
    if match:
        yield Finding(EDITED, "strong", f"Content Credentials name an editor: {match.group()}")

    actions = [text for name, text in evidence.xmp if name == "action"]
    if actions:
        steps = ", ".join(dict.fromkeys(actions))
        yield Finding(EDITED, "possible", f"XMP history with {len(actions)} step(s): {steps[:80]}")
    if evidence.save_for_web:
        yield Finding(EDITED, "strong", "exported with “Save for Web” from an Adobe program")
    if evidence.photoshop_layers:
        yield Finding(EDITED, "strong", "holds Photoshop layers")


def _check_messenger(evidence: _Evidence, kind: str, file_name: str) -> Iterator[Finding]:
    if b"FBMD" in evidence.iptc:
        yield Finding(MESSENGER, "strong", "carries a mark that Facebook and Instagram add")
    for pattern, app in FILE_NAMES:
        if re.match(pattern, file_name, re.IGNORECASE):
            yield Finding(MESSENGER, "possible", f"the file name is typical for {app}")
    app = MESSENGER_SIZES.get(evidence.longest_side)
    if kind == "jpeg" and app and not evidence.has_metadata:
        detail = f"{evidence.longest_side} px without metadata is typical for {app}, but also for websites"
        yield Finding(MESSENGER, "weak", detail)
