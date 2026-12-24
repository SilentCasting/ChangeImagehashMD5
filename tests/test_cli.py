from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from conftest import make_image

from changeimagehash.cli import main


def test_cli_saves_copies(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    make_image(tmp_path / "a.png")
    make_image(tmp_path / "b.jpg")

    assert main([str(tmp_path)]) == 0

    assert (tmp_path / "a_unique.png").exists()
    assert (tmp_path / "b_unique.jpg").exists()
    assert "Done: 2 changed, 0 failed." in capsys.readouterr().out


def test_cli_json_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    image = make_image(tmp_path / "a.png")

    assert main([str(image), "--overwrite", "--json"]) == 0

    [entry] = json.loads(capsys.readouterr().out)
    assert entry["source"] == entry["output"] == str(image)
    assert entry["md5_before"] != entry["md5_after"]


def test_cli_nothing_found(tmp_path: Path) -> None:
    assert main([str(tmp_path)]) == 2


def test_cli_rejects_overwrite_with_output_dir(tmp_path: Path) -> None:
    image = make_image(tmp_path / "a.png")
    with pytest.raises(SystemExit, match="2"):
        main([str(image), "--overwrite", "-o", str(tmp_path / "out")])


@pytest.mark.parametrize(
    "options",
    [
        ["--md5-prefix", "xyz"],
        ["--md5-prefix", "abcdef"],
        ["--copies", "0"],
        ["--copies", "2", "--overwrite"],
        ["--restore", "--md5-prefix", "ab"],
        ["--restore", "--find-duplicates"],
        ["--restore", "--no-marker"],
    ],
)
def test_cli_rejects_bad_options(tmp_path: Path, options: list[str]) -> None:
    image = make_image(tmp_path / "a.png")
    with pytest.raises(SystemExit, match="2"):
        main([str(image), *options])
    assert list(tmp_path.iterdir()) == [image]


def test_cli_copies_prefix_and_report(tmp_path: Path) -> None:
    image = make_image(tmp_path / "a.png")
    report = tmp_path / "report.csv"

    assert main([str(image), "-n", "3", "--md5-prefix", "ab", "--report", str(report)]) == 0

    with report.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert [Path(row["output"]).name for row in rows] == ["a_unique.png", "a_unique_2.png", "a_unique_3.png"]
    assert len({row["md5_after"] for row in rows}) == 3
    assert all(row["md5_after"].startswith("ab") for row in rows)


def test_cli_restore(tmp_path: Path) -> None:
    image = make_image(tmp_path / "a.jpg")
    original = image.read_bytes()

    assert main([str(image), "--overwrite"]) == 0
    assert image.read_bytes() != original
    assert main([str(image), "--restore", "--overwrite"]) == 0
    assert image.read_bytes() == original
    assert main([str(image), "--restore"]) == 1, "an untouched file cannot be restored"


def test_cli_no_marker(tmp_path: Path) -> None:
    image = make_image(tmp_path / "a.png")
    assert main([str(image), "--no-marker"]) == 0
    assert b"CIH:" not in (tmp_path / "a_unique.png").read_bytes()


def test_cli_find_duplicates(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for name in ("a.png", "b.png", "c.jpg"):
        make_image(tmp_path / name)

    assert main([str(tmp_path), "--find-duplicates", "--json"]) == 0

    [group] = json.loads(capsys.readouterr().out)
    assert [Path(path).name for path in group["files"]] == ["a.png", "b.png"]
    assert len(list(tmp_path.iterdir())) == 3, "nothing may be written"
