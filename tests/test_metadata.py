from __future__ import annotations

import io
import struct
import zlib
from pathlib import Path

import pytest
from conftest import make_image
from PIL import Image, ImageChops, ImageCms, PngImagePlugin, TiffImagePlugin

from changeimagehash.cli import main
from changeimagehash.core import change_hash, clean_metadata
from changeimagehash.formats import FormatError
from changeimagehash.metadata import remove_metadata

SECRET = b"SECRET"
XMP = b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>SECRET</x:xmpmeta>"
ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def picture(mode: str = "RGB") -> Image.Image:
    image = Image.new("RGB", (40, 30))
    image.putdata([(x * 6, y * 8, (x * y) % 256) for y in range(30) for x in range(40)])
    return image.convert(mode)


def exif_with_everything(orientation: int = 6) -> Image.Exif:
    exif = Image.Exif()
    exif[0x010F] = "SECRET camera"
    exif[0x0112] = orientation
    exif.get_ifd(0x8769)[0x9286] = b"ASCII\0\0\0SECRET comment"
    exif.get_ifd(0x8825).update({1: "N", 2: (50.0, 27.0, 0.0), 29: "SECRET"})
    return exif


def save(image: Image.Image, kind: str, **options: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, kind, **options)
    return buffer.getvalue()


def frames(data: bytes) -> list[tuple[bytes, object]]:
    """Return the decoded pixels and duration of every frame."""
    with Image.open(io.BytesIO(data)) as image:
        result = []
        for index in range(getattr(image, "n_frames", 1)):
            image.seek(index)
            image.load()
            result.append((image.mode.encode() + image.tobytes(), image.info.get("duration")))
        return result


def check(data: bytes, *expected: str) -> bytes:
    """Clean ``data`` and verify what every format has to guarantee."""
    cleaned, removed = remove_metadata(data)
    assert set(expected) <= set(removed)
    assert SECRET not in cleaned
    assert frames(cleaned) == frames(data)
    assert remove_metadata(cleaned) == (cleaned, []), "a clean file has nothing left to remove"
    return cleaned


def info(data: bytes) -> dict:
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        return image.info


def exif_of(data: bytes) -> dict:
    with Image.open(io.BytesIO(data)) as image:
        return dict(image.getexif())


@pytest.mark.parametrize("mode", ["RGB", "L", "CMYK"])
@pytest.mark.parametrize("progressive", [False, True])
def test_jpeg(mode: str, progressive: bool) -> None:
    data = save(
        picture(mode),
        "JPEG",
        exif=exif_with_everything(),
        xmp=XMP,
        comment=SECRET,
        icc_profile=ICC,
        dpi=(300, 300),
        progressive=progressive,
        restart_marker_blocks=2,
    )
    iptc = b"Photoshop 3.0\x00SECRET"
    data = data[:2] + b"\xff\xed" + struct.pack(">H", len(iptc) + 2) + iptc + data[2:] + b"SECRET tail"

    cleaned = check(data, "EXIF", "GPS", "XMP", "Comment", "Photoshop data / IPTC", "Data after the image")

    assert exif_of(cleaned) == {0x0112: 6}, "orientation must survive, alone"
    assert info(cleaned)["icc_profile"] == ICC
    assert info(cleaned)["dpi"] == (300, 300)


def test_jpeg_with_normal_orientation_keeps_no_exif() -> None:
    cleaned = check(save(picture(), "JPEG", exif=exif_with_everything(1)), "EXIF", "GPS")
    assert b"Exif" not in cleaned


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "P", "I;16"])
def test_png(mode: str) -> None:
    text = PngImagePlugin.PngInfo()
    text.add_text("parameters", "SECRET prompt")
    text.add_text("Comment", "SECRET " * 50, zip=True)
    text.add_itxt("XML:com.adobe.xmp", XMP.decode())
    image = Image.new("I;16", (8, 8), 40000) if mode == "I;16" else picture(mode)
    data = save(image, "PNG", exif=exif_with_everything(), pnginfo=text, icc_profile=ICC, dpi=(300, 300))
    date = b"tIME" + bytes(7)
    chunk = struct.pack(">I", 7) + date + struct.pack(">I", zlib.crc32(date))
    data = data[:33] + chunk + data[33:] + SECRET

    cleaned = check(data, "EXIF", "GPS", "XMP", "Text fields", "Date", "Data after the image")

    assert exif_of(cleaned) == {0x0112: 6}
    assert info(cleaned)["icc_profile"] == ICC
    assert "dpi" in info(cleaned)


@pytest.mark.parametrize("lossless", [False, True])
def test_webp(lossless: bool) -> None:
    data = save(
        picture("RGBA"), "WEBP", exif=exif_with_everything(), xmp=XMP, icc_profile=ICC, lossless=lossless
    )
    cleaned = check(data + SECRET, "EXIF", "GPS", "XMP", "Data after the image")
    assert exif_of(cleaned) == {0x0112: 6}
    assert info(cleaned)["icc_profile"] == ICC


@pytest.mark.parametrize("kind", ["GIF", "WEBP", "PNG"])
def test_animation(kind: str) -> None:
    more = [picture().rotate(angle) for angle in (90, 180)]
    options = {"comment": SECRET} if kind == "GIF" else {"exif": exif_with_everything()}
    data = save(picture(), kind, save_all=True, append_images=more, duration=[50, 70, 90], loop=3, **options)
    assert len(frames(data)) == 3
    cleaned = check(data, "Comment" if kind == "GIF" else "EXIF")
    assert info(cleaned)["loop"] == info(data)["loop"]


def test_gif_xmp() -> None:
    data = save(picture("P"), "GIF")
    # XMP in GIF is raw text followed by a "magic trailer" that ends the block chain.
    block = b"\x21\xff\x0bXMP DataXMP" + XMP + b"\x01" + bytes(range(255, -1, -1)) + b"\x00"
    check(data[:-1] + block + b"\x3b", "XMP")


@pytest.mark.parametrize("compression", ["raw", "tiff_lzw", "jpeg"])
@pytest.mark.parametrize("prefix", [b"II", b"MM"])
def test_tiff(compression: str, prefix: bytes) -> None:
    if prefix == b"MM" and compression != "raw":
        pytest.skip("Pillow writes compressed TIFF files in the native byte order only")
    tags = TiffImagePlugin.ImageFileDirectory_v2(prefix=prefix)
    tags[270], tags[305], tags[315], tags[700] = "SECRET title", "SECRET app", "SECRET", XMP
    tags[274] = 6
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9286] = b"ASCII\0\0\0SECRET comment"
    has_exif = compression == "raw"  # Pillow cannot write EXIF into compressed TIFF files
    if has_exif:
        tags[0x8769] = dict(exif.get_ifd(0x8769))
        tags[0x8825] = {1: "N", 2: (50.0, 27.0, 0.0), 29: "SECRET"}
    # Pillow picks the big-endian byte order only for this pixel format.
    image = Image.new("I;16B", (8, 8), 40000) if prefix == b"MM" else picture()
    data = save(image, "TIFF", tiffinfo=tags, compression=compression, icc_profile=ICC, dpi=(300, 300))
    assert data.startswith(prefix)

    cleaned = check(data, "XMP", "Text fields", *(["EXIF", "GPS"] if has_exif else []))

    assert exif_of(cleaned)[274] == 6
    assert info(cleaned)["icc_profile"] == ICC
    assert len(cleaned) == len(data)


def test_multi_page_tiff() -> None:
    pages = [picture().rotate(180), picture("L")]
    data = save(picture(), "TIFF", save_all=True, append_images=pages, software="SECRET")
    assert len(frames(check(data, "Text fields"))) == 3


def test_clean_image_is_skipped(image_file: Path) -> None:
    assert clean_metadata(image_file) is None
    assert list(image_file.parent.iterdir()) == [image_file]


@pytest.mark.parametrize("marker", [True, False])
def test_removes_data_added_by_this_app(tmp_path: Path, marker: bool) -> None:
    image = make_image(tmp_path / "a.jpg")
    original = image.read_bytes()
    change_hash(image, overwrite=True, marker=marker)
    clean_metadata(image, overwrite=True)
    assert image.read_bytes() == original


def test_damaged_files_are_refused(image_file: Path) -> None:
    if image_file.suffix == ".bmp":
        pytest.skip("BMP files are not parsed")
    data = image_file.read_bytes()
    for size in range(12, len(data), max(1, len(data) // 60)):
        # Any cut must give a clear error or, if only padding is lost, a readable image.
        try:
            cleaned, _ = remove_metadata(data[:size])
        except FormatError:
            continue
        assert image_file.suffix == ".tiff"
        assert cleaned == data[:size]


def test_unsupported_type_is_refused() -> None:
    with pytest.raises(FormatError):
        remove_metadata(b"plain text")


def test_cli_strip_metadata(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(save(picture(), "JPEG", exif=exif_with_everything()))
    make_image(tmp_path / "plain.png")

    assert main([str(tmp_path), "--strip-metadata"]) == 0

    output = capsys.readouterr().out
    assert "[Removed: EXIF, GPS]" in output
    assert "Done: 1 cleaned, 1 without metadata, 0 failed." in output
    names = sorted(path.name for path in tmp_path.iterdir())
    assert names == ["photo.jpg", "photo_clean.jpg", "plain.png"]
    with Image.open(photo) as before, Image.open(tmp_path / "photo_clean.jpg") as after:
        assert ImageChops.difference(before, after).getbbox() is None
