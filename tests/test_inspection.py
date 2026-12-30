from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import pytest
from conftest import make_image
from PIL import Image, PngImagePlugin, TiffImagePlugin
from test_metadata import picture, save

from changeimagehash.cli import main
from changeimagehash.core import change_hash, clean_metadata
from changeimagehash.formats import FormatError
from changeimagehash.inspection import AI, EDITED, MESSENGER, NO_SIGNS, Inspection, inspect_image

SOURCE = "http://cv.iptc.org/newscodes/digitalsourcetype/"
SETTINGS = "a cat\nNegative prompt: dog\nSteps: 20, Sampler: Euler a, CFG scale: 7, Seed: 1"


def inspect(tmp_path: Path, data: bytes, name: str = "image.bin") -> Inspection:
    path = tmp_path / name
    path.write_bytes(data)
    return inspect_image(path)


def verdicts(result: Inspection) -> tuple[str, str, str]:
    return result.verdict(AI), result.verdict(EDITED), result.verdict(MESSENGER)


def xmp(properties: str) -> bytes:
    return f"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about=""
 xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:e="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
 xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/" xmlns:tc="http://www.tc260.org.cn/ns/AIGC/1.0/"
 xmlns:stEvt="http://ns.adobe.com/xap/1.0/sType/ResourceEvent#">{properties}</rdf:Description></rdf:RDF>
</x:xmpmeta>""".encode()


def png_with(**texts: str) -> bytes:
    info = PngImagePlugin.PngInfo()
    for name, text in texts.items():
        info.add_text(name, text)
    return save(picture(), "PNG", pnginfo=info)


def jpeg_with(marker: int, *bodies: bytes) -> bytes:
    data = save(picture(), "JPEG")
    segments = b"".join(bytes([0xFF, marker]) + struct.pack(">H", len(b) + 2) + b for b in bodies)
    return data[:20] + segments + data[20:]


def comment_exif(text: bytes) -> Image.Exif:
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9286] = text
    return exif


@pytest.mark.parametrize("extension", [".png", ".jpg", ".gif", ".webp", ".bmp", ".tiff"])
def test_plain_image_has_no_signs(tmp_path: Path, extension: str) -> None:
    result = inspect_image(make_image(tmp_path / f"a{extension}"))
    assert verdicts(result) == (NO_SIGNS,) * 3
    assert any("no metadata" in note for note in result.notes)


@pytest.mark.parametrize(
    "texts",
    [
        {"parameters": SETTINGS},
        {"prompt": '{"3": {"class_type": "KSampler"}}'},
        {"workflow": '{"nodes": []}'},
        {"Software": "NovelAI"},
        {"Comment": '{"steps": 28, "sampler": "k_euler"}'},
        {"invokeai_metadata": "{}"},
    ],
)
def test_ai_in_png_text(tmp_path: Path, texts: dict[str, str]) -> None:
    assert verdicts(inspect(tmp_path, png_with(**texts))) == ("strong", NO_SIGNS, NO_SIGNS)


@pytest.mark.parametrize("kind", ["JPEG", "WEBP"])
@pytest.mark.parametrize("encoding", ["ascii", "utf-16-le", "utf-16-be"])
def test_ai_in_exif_comment(tmp_path: Path, kind: str, encoding: str) -> None:
    header = b"ASCII\0\0\0" if encoding == "ascii" else b"UNICODE\0"
    data = save(picture(), kind, exif=comment_exif(header + SETTINGS.encode(encoding)))
    assert inspect(tmp_path, data).verdict(AI) == "strong"


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP"])
@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("trainedAlgorithmicMedia", ("strong", NO_SIGNS, NO_SIGNS)),
        ("compositeWithTrainedAlgorithmicMedia", ("strong", NO_SIGNS, NO_SIGNS)),
        ("digitalCapture", (NO_SIGNS,) * 3),
    ],
)
def test_source_type_in_xmp(tmp_path: Path, kind: str, term: str, expected: tuple[str, ...]) -> None:
    packet = xmp(f"<e:DigitalSourceType>{SOURCE}{term}</e:DigitalSourceType>")
    if kind == "PNG":
        info = PngImagePlugin.PngInfo()
        info.add_itxt("XML:com.adobe.xmp", packet.decode())
        data = save(picture(), "PNG", pnginfo=info)
    else:
        data = save(picture(), kind, xmp=packet)
    assert verdicts(inspect(tmp_path, data)) == expected


def test_content_credentials(tmp_path: Path) -> None:
    claim = b"jumb c2pa ... " + SOURCE.encode() + b"trainedAlgorithmicMedia ... Adobe Photoshop 26"
    middle = claim.index(b"Algorithmic")  # a term can be cut in half by the split
    header = b"\x00\x00\x00\x99jumb"
    parts = [
        b"JP\x00\x01\x00\x00\x00\x01" + header + claim[:middle],
        b"JP\x00\x01\x00\x00\x00\x02" + header + claim[middle:],
    ]
    result = inspect(tmp_path, jpeg_with(0xEB, *parts))
    assert verdicts(result) == ("strong", "strong", NO_SIGNS)
    assert any("not verified" in note for note in result.notes)

    png = save(picture(), "PNG")
    chunk = struct.pack(">I", len(claim)) + b"caBX" + claim + struct.pack(">I", zlib.crc32(b"caBX" + claim))
    assert inspect(tmp_path, png[:33] + chunk + png[33:]).verdict(AI) == "strong"


def test_aigc_label(tmp_path: Path) -> None:
    label = '{"Label":"1","ContentProducer":"001"}'
    packet = xmp("<tc:AIGC>" + label.replace('"', "&quot;") + "</tc:AIGC>")
    assert inspect(tmp_path, save(picture(), "JPEG", xmp=packet)).verdict(AI) == "strong"
    assert inspect(tmp_path, png_with(AIGC='{"AIGC":' + label + "}")).verdict(AI) == "strong"


def test_mentioning_a_tool_is_not_a_strong_sign(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[270] = "Our visit to the Midjourney office"
    assert inspect(tmp_path, save(picture(), "JPEG", exif=exif)).verdict(AI) == "possible"
    texts = {"Title": "Photoshop and OpenAI", "Comment": "Steps: 20 to the castle", "prompt": "hello"}
    assert verdicts(inspect(tmp_path, png_with(**texts))) == (NO_SIGNS,) * 3


def test_edited(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[305] = "Adobe Photoshop 26.0 (Windows)"
    assert verdicts(inspect(tmp_path, save(picture(), "JPEG", exif=exif))) == (NO_SIGNS, "strong", NO_SIGNS)
    history = (
        '<xmpMM:History><rdf:Seq><rdf:li stEvt:action="saved" stEvt:softwareAgent="GIMP 2.10"/>'
        "</rdf:Seq></xmpMM:History>"
    )
    result = inspect(tmp_path, save(picture(), "WEBP", xmp=xmp(history)))
    assert [f.strength for f in result.findings if f.category == EDITED] == ["strong", "possible"]
    assert inspect(tmp_path, jpeg_with(0xEC, b"Ducky\x00")).verdict(EDITED) == "strong"
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags[37724] = b"Adobe Photoshop Document Data Block"
    assert inspect(tmp_path, save(picture(), "TIFF", tiffinfo=tags)).verdict(EDITED) == "strong"


def test_camera_software_is_not_an_editor(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[271], exif[272], exif[305] = "Canon", "Canon EOS R5", "Firmware Version 1.0.1"
    result = inspect(tmp_path, save(picture(), "JPEG", exif=exif))
    assert verdicts(result) == (NO_SIGNS,) * 3 and not result.notes


@pytest.mark.parametrize(
    ("name", "app"),
    [
        ("photo_2026-12-31_10-11-12 (2).jpg", "Telegram"),
        ("IMG-20261231-WA0001.jpg", "WhatsApp"),
        ("WhatsApp Image 2026-12-31 at 10.11.12.jpeg", "WhatsApp"),
        ("signal-2026-12-31-10-11-12-123.jpg", "Signal"),
        ("IMG-0123456789abcdef0123456789abcdef-V.jpg", "Viber"),
        ("received_123456789012345.jpeg", "Facebook Messenger"),
        ("mmexport1767100000000.jpg", "WeChat"),
        ("IMG_20261231_101112.jpg", None),
        ("photo_1.jpg", None),
        ("image-V.jpg", None),
    ],
)
def test_file_names(tmp_path: Path, name: str, app: str | None) -> None:
    result = inspect(tmp_path, save(picture(), "JPEG"), name)
    assert result.verdict(MESSENGER) == ("possible" if app else NO_SIGNS)
    assert not app or app in result.findings[0].detail


def test_messenger_marks(tmp_path: Path) -> None:
    facebook = b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x0d\x1c\x02\x28\x00\x08FBMD0100\x00"
    assert inspect(tmp_path, jpeg_with(0xED, facebook)).verdict(MESSENGER) == "strong"

    large = Image.new("RGB", (960, 1280))
    assert inspect(tmp_path, save(large, "JPEG")).verdict(MESSENGER) == "weak"
    exif = Image.Exif()
    exif[271] = "Canon"
    assert inspect(tmp_path, save(large, "JPEG", exif=exif)).verdict(MESSENGER) == NO_SIGNS
    assert inspect(tmp_path, save(large, "PNG")).verdict(MESSENGER) == NO_SIGNS


def test_signs_disappear_with_the_metadata(tmp_path: Path) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(png_with(parameters=SETTINGS))
    clean_metadata(image, overwrite=True)
    result = inspect_image(image)
    assert result.verdict(AI) == NO_SIGNS and result.notes
    change_hash(image, overwrite=True)
    assert any("changed by this app" in note for note in inspect_image(image).notes)


def test_damaged_metadata_and_wrong_files(tmp_path: Path) -> None:
    assert (
        inspect(tmp_path, save(picture(), "JPEG", xmp=b"<broken", exif=b"Exif\0\0II*\0\xff\xff")).findings
        == []
    )
    with pytest.raises(FormatError):
        inspect(tmp_path, b"plain text")
    with pytest.raises(FormatError):
        inspect(tmp_path, save(picture(), "JPEG")[:300])


def test_cli_inspect(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a.png").write_bytes(png_with(parameters=SETTINGS))
    assert main([str(tmp_path), "--inspect"]) == 0
    output = capsys.readouterr().out
    assert "AI-generated: strong" in output and "Edited: no signs found" in output and "not proof" in output
    assert main([str(tmp_path), "--inspect", "--json"]) == 0
    [row] = json.loads(capsys.readouterr().out)
    assert row["verdicts"] == {"ai": "strong", "edited": NO_SIGNS, "messenger": NO_SIGNS}
    assert len(list(tmp_path.iterdir())) == 1
