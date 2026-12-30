from __future__ import annotations

import io
import json
import struct
from pathlib import Path

import pytest
from conftest import make_image
from PIL import Image, PngImagePlugin, TiffImagePlugin
from test_metadata import XMP, exif_of, exif_with_everything, frames, info, picture, save

from changeimagehash.cli import main
from changeimagehash.core import change_hash, edit_metadata, read_metadata, restore_original
from changeimagehash.formats import FormatError, inject, strip
from changeimagehash.metadata import remove_metadata
from changeimagehash.tags import read_tags, write_tags

VALUES = {
    "title": "Захід сонця",
    "description": 'Озеро & ліс <ввечері>, "тиша"\nДругий рядок',
    "author": "Ігор Їжак",
    "copyright": "© 2026 Ігор",
    "keywords": "природа, озеро, sunset",
    "date": "2026-12-31 18:30:00",
}
OLD_XMP = b"""<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:crs="http://example.com/crs/"
 xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" crs:Exposure="+0.50" photoshop:DateCreated="2001-01-01">
<dc:creator><rdf:Seq><rdf:li>OLD author</rdf:li></rdf:Seq></dc:creator>
<dc:title><rdf:Alt><rdf:li xml:lang="x-default">Kept title</rdf:li></rdf:Alt></dc:title>
</rdf:Description></rdf:RDF></x:xmpmeta>"""


@pytest.mark.parametrize("extension", [".png", ".jpg", ".gif", ".webp", ".tiff"])
def test_write_read_and_remove(tmp_path: Path, extension: str) -> None:
    image = make_image(tmp_path / f"a{extension}")
    original = image.read_bytes()

    result = edit_metadata(image, VALUES)

    assert result.output.name == f"a_edited{extension}"
    assert image.read_bytes() == original
    edited = result.output.read_bytes()
    assert read_metadata(result.output) == VALUES
    assert frames(edited) == frames(original)
    cleaned, _ = remove_metadata(edited)
    assert read_tags(cleaned) == {}
    assert frames(cleaned) == frames(original)


@pytest.mark.parametrize("extension", [".png", ".jpg", ".gif", ".webp", ".tiff"])
def test_only_given_fields_change(tmp_path: Path, extension: str) -> None:
    data = write_tags(make_image(tmp_path / f"a{extension}").read_bytes(), VALUES)

    data = write_tags(data, {"author": "New", "title": "", "date": "2020-01-02"})

    assert read_tags(data) == {**VALUES, "author": "New", "date": "2020-01-02"}
    for encoding in ("utf-8", "utf-16-le"):
        assert VALUES["author"].encode(encoding) not in data, "the old value must be gone"


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP"])
def test_existing_metadata_is_kept(kind: str) -> None:
    exif = exif_with_everything()
    exif[0x013B] = "OLD author"
    exif.get_ifd(0x8769).update({0x9003: "2001:01:01 00:00:00", 0x9291: "12", 0x829A: 0.5})
    options = {"exif": exif, "icc_profile": info(save(picture(), "JPEG")).get("icc_profile")}
    if kind == "PNG":
        text = PngImagePlugin.PngInfo()
        text.add_itxt("XML:com.adobe.xmp", OLD_XMP.decode())
        text.add_text("Author", "OLD author")
        text.add_text("parameters", "a prompt")
        options["pnginfo"] = text
    else:
        options["xmp"] = OLD_XMP
    data = save(picture(), kind, **options)
    assert read_tags(data) == {"title": "Kept title", "author": "OLD author", "date": "2001-01-01"}

    new = write_tags(data, {"author": "New", "date": "2026-12-31"})

    assert read_tags(new) == {"title": "Kept title", "author": "New", "date": "2026-12-31"}
    assert b"OLD" not in new and b"2001" not in new
    assert b"Exposure" in new, "properties of other programs must survive"
    assert frames(new) == frames(data)
    assert exif_of(new)[0x0112] == 6 and exif_of(new)[0x010F] == "SECRET camera"
    with Image.open(io.BytesIO(new)) as image:
        details, gps = image.getexif().get_ifd(0x8769), image.getexif().get_ifd(0x8825)
        assert details[0x829A] == 0.5 and details[0x9003] == "2026:12:31 00:00:00"
        assert 0x9291 not in details, "fractions of a second belong to the old date"
        assert gps[2] == (50.0, 27.0, 0.0)
    if kind == "PNG":
        assert info(new)["parameters"] == "a prompt"


def test_jpeg_iptc_is_updated() -> None:
    def dataset(number: int, text: bytes) -> bytes:
        return b"\x1c\x02" + bytes([number]) + struct.pack(">H", len(text)) + text

    records = dataset(80, b"OLD author") + dataset(5, b"Old title") + dataset(90, b"Kyiv")
    resources = b"Photoshop 3.0\x00"
    for number, body in ((0x03ED, b"DPI data"), (0x0425, b"checksum"), (0x0404, records)):
        padding = b"\x00" * (len(body) % 2)
        resources += b"8BIM" + struct.pack(">HHI", number, 0, len(body)) + body + padding
    data = save(picture(), "JPEG")
    data = data[:20] + b"\xff\xed" + struct.pack(">H", len(resources) + 2) + resources + data[20:]
    assert read_tags(data) == {"title": "Old title", "author": "OLD author"}

    new = write_tags(data, {"author": "New"})

    assert read_tags(new) == {"title": "Old title", "author": "New"}
    assert b"OLD author" not in new and b"checksum" not in new
    assert b"Kyiv" in new and b"DPI data" in new
    assert frames(new) == frames(data)


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
@pytest.mark.parametrize("lossless", [False, True])
def test_simple_webp_gets_a_valid_header(mode: str, lossless: bool) -> None:
    data = save(picture(mode).crop((0, 0, 39, 17)), "WEBP", lossless=lossless)
    new = write_tags(data, {"title": "x"})
    with Image.open(io.BytesIO(new)) as image:
        assert image.size == (39, 17)
    assert frames(new) == frames(data)


@pytest.mark.parametrize("kind", ["GIF", "WEBP", "PNG"])
def test_animation_survives(kind: str) -> None:
    more = [picture().rotate(90), picture().rotate(180)]
    data = save(picture(), kind, save_all=True, append_images=more, duration=[50, 70, 90], loop=3)
    new = write_tags(write_tags(data, {"title": "one"}), {"title": "two"})
    assert frames(new) == frames(data) and len(frames(new)) == 3
    assert info(new)["loop"] == info(data)["loop"]
    assert read_tags(new) == {"title": "two"}


def test_tiff_pages_and_tags_survive() -> None:
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags[305], tags[700] = "Some app", OLD_XMP
    pages = [picture().rotate(180), picture("L")]
    data = save(picture(), "TIFF", save_all=True, append_images=pages, tiffinfo=tags)
    new = write_tags(data, VALUES)
    assert frames(new) == frames(data) and len(frames(new)) == 3
    assert exif_of(new)[305] == "Some app"
    assert read_tags(new) == VALUES
    big_endian = save(Image.new("I;16B", (8, 8), 40000), "TIFF")
    assert big_endian.startswith(b"MM")
    assert read_tags(write_tags(big_endian, VALUES)) == VALUES


def phone_photo() -> bytes:
    """A JPEG with an MPF segment, which finds an extra image by its distance from itself."""
    data = save(picture(), "JPEG", exif=exif_with_everything())
    end = data.index(b"\xff\xdb")
    mpf = b"\xff\xe2" + struct.pack(">H", 14) + b"MPF\x00" + b"distance"
    return data[:end] + mpf + data[end:] + save(picture("L"), "JPEG")


def test_extra_images_of_phone_photos_stay_reachable() -> None:
    data = phone_photo()
    after_mpf = data[data.index(b"MPF\x00") :]
    assert write_tags(data, VALUES).endswith(after_mpf)
    changed, _ = inject(data, b"abc")
    assert changed != data and changed.endswith(after_mpf)


def test_hash_marker_is_dropped(tmp_path: Path) -> None:
    image = make_image(tmp_path / "a.png")
    change_hash(image, overwrite=True)
    edit_metadata(image, {"title": "x"}, overwrite=True)
    data = image.read_bytes()
    assert b"CIH:" not in data
    # Changing the hash afterwards can still be undone, back to the edited file.
    change_hash(image, overwrite=True)
    restore_original(image, overwrite=True)
    assert image.read_bytes() == data and strip(data) is None


@pytest.mark.parametrize(
    "values",
    [{"date": "31.12.2026"}, {"date": "2026-02-30"}, {"title": "a\x00b"}, {"color": "red"}, {"title": " "}],
)
def test_bad_values_are_refused(tmp_path: Path, values: dict[str, str]) -> None:
    image = make_image(tmp_path / "a.png")
    with pytest.raises(ValueError):
        edit_metadata(image, values)
    assert list(tmp_path.iterdir()) == [image]


def test_unusable_files_are_refused(tmp_path: Path) -> None:
    with pytest.raises(FormatError, match="BMP"):
        write_tags(make_image(tmp_path / "a.bmp").read_bytes(), VALUES)
    with pytest.raises(FormatError, match="does not fit"):
        write_tags(save(picture(), "JPEG"), {"title": "x" * 70000})
    for xmp in (b"<broken", XMP, b"<!DOCTYPE a>" + OLD_XMP):
        with pytest.raises(FormatError, match="XMP"):
            write_tags(save(picture(), "JPEG", xmp=xmp), VALUES)


def test_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    make_image(tmp_path / "a.png")
    make_image(tmp_path / "b.jpg")
    out = tmp_path / "out"

    assert (
        main([str(tmp_path), "--set-meta", "author=Я = я", "--set-meta", "Keywords=a;b", "-o", str(out)]) == 0
    )
    assert "Done: 2 edited, 0 failed." in capsys.readouterr().out
    assert main([str(out), "--show-meta", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [Path(row.pop("file")).name for row in rows] == ["a_edited.png", "b_edited.jpg"]
    assert rows == [{"author": "Я = я", "keywords": "a, b"}] * 2
    for wrong in ("author", "color=red", "date=tomorrow", "title="):
        with pytest.raises(SystemExit, match="2"):
            main([str(tmp_path), "--set-meta", wrong])
