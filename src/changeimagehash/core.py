"""Core logic shared by the desktop app and the command line tool."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import tempfile
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from changeimagehash.formats import make_payload, plan_injection, strip
from changeimagehash.metadata import remove_metadata
from changeimagehash.tags import check_values, read_tags, write_tags

Key = TypeVar("Key", bound=Hashable)

# Extensions picked up when scanning folders (unless "all files" is enabled).
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".jfif", ".gif", ".webp", ".bmp", ".tif", ".tiff"})

# Added to the file name when saving a copy: photo.png -> photo_unique.png
DEFAULT_SUFFIX = "_unique"
RESTORED_SUFFIX = "_restored"
CLEAN_SUFFIX = "_clean"
EDITED_SUFFIX = "_edited"

# Shown as the method of a restored file.
METHOD_RESTORED = "Restored original"

# Every extra character makes the MD5 prefix search 16 times slower.
MAX_PREFIX_LENGTH = 5


class NotRestorableError(ValueError):
    """Raised when a file holds no intact marker to restore the original from."""


@dataclass(frozen=True)
class Hashes:
    """MD5 and SHA-256 digests of a file's contents, as hex strings."""

    md5: str
    sha256: str

    @classmethod
    def of(cls, data: bytes) -> Hashes:
        return cls(hashlib.md5(data).hexdigest(), hashlib.sha256(data).hexdigest())


@dataclass(frozen=True)
class Result:
    """Outcome of changing the hash of one file."""

    source: Path
    output: Path
    method: str
    before: Hashes
    after: Hashes


def check_prefix(prefix: str) -> str:
    """Return ``prefix`` in lower case, or raise ``ValueError`` if it is unusable."""
    prefix = prefix.strip().lower()
    if not re.fullmatch(rf"[0-9a-f]{{0,{MAX_PREFIX_LENGTH}}}", prefix):
        raise ValueError(f"MD5 prefix must be up to {MAX_PREFIX_LENGTH} characters from 0-9 and a-f")
    return prefix


def randomize(data: bytes, md5_prefix: str = "", marker: bool = True) -> tuple[bytes, str]:
    """Return ``(new_data, method)`` whose MD5 is new and starts with ``md5_prefix``.

    A marked payload left by an earlier run is replaced, so files do not keep
    growing. Without ``marker`` only random text is added, which cannot be undone.
    """
    prefix = check_prefix(md5_prefix)
    original = strip(data)
    if original is None:
        original = data

    plan = plan_injection(original, short_tail=bool(prefix))
    head_hash = hashlib.md5(plan.head)
    # Only the nonce at the end of the payload changes between attempts.
    fixed = make_payload(original, "") if marker else b""
    seed = secrets.token_hex(12)
    counter = secrets.randbits(32)
    while True:
        tail = plan.build_tail(fixed + f"{seed}{counter:08x}".encode("ascii"))
        attempt = head_hash.copy()
        attempt.update(tail)
        if attempt.hexdigest().startswith(prefix):
            return plan.head + tail, plan.method
        counter = (counter + 1) % 2**32


def output_path_for(source: Path, suffix: str = DEFAULT_SUFFIX, output_dir: Path | None = None) -> Path:
    """Pick a free path for the copy, adding _2, _3, ... if the name is taken."""
    folder = output_dir or source.parent
    candidate = folder / f"{source.stem}{suffix}{source.suffix}"
    counter = 2
    while candidate.exists():
        candidate = folder / f"{source.stem}{suffix}_{counter}{source.suffix}"
        counter += 1
    return candidate


def _write_atomic(target: Path, data: bytes, mode_from: Path) -> None:
    """Write via a temp file and rename, so a crash never leaves half a file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(data)
        shutil.copymode(mode_from, tmp_name)
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _save(
    source: Path,
    data: bytes,
    new_data: bytes,
    method: str,
    overwrite: bool,
    suffix: str,
    output_dir: str | os.PathLike[str] | None,
) -> Result:
    if overwrite:
        target = source
    else:
        target = output_path_for(source, suffix, Path(output_dir) if output_dir else None)
    _write_atomic(target, new_data, mode_from=source)
    return Result(source, target, method, Hashes.of(data), Hashes.of(new_data))


def change_hash(
    source: str | os.PathLike[str],
    *,
    overwrite: bool = False,
    suffix: str = DEFAULT_SUFFIX,
    output_dir: str | os.PathLike[str] | None = None,
    md5_prefix: str = "",
    marker: bool = True,
) -> Result:
    """Give ``source`` a new MD5/SHA-256 hash without changing how it looks.

    By default the original is left untouched and a copy is written next to
    it (or into ``output_dir``). With ``overwrite=True`` the original file is
    replaced instead. ``md5_prefix`` asks for an MD5 that starts with those
    characters, for example ``"c0de"``. ``marker=False`` leaves out the marker
    that ``restore_original`` needs, so keep the original file yourself.
    """
    source = Path(source)
    data = source.read_bytes()
    new_data, method = randomize(data, md5_prefix, marker)
    return _save(source, data, new_data, method, overwrite, suffix, output_dir)


def restore_original(
    source: str | os.PathLike[str],
    *,
    overwrite: bool = False,
    suffix: str = RESTORED_SUFFIX,
    output_dir: str | os.PathLike[str] | None = None,
) -> Result:
    """Undo ``change_hash``: write back the exact original bytes and hash."""
    source = Path(source)
    data = source.read_bytes()
    original = strip(data)
    if original is None:
        raise NotRestorableError("no marker found, or the file was edited since")
    return _save(source, data, original, METHOD_RESTORED, overwrite, suffix, output_dir)


def clean_metadata(
    source: str | os.PathLike[str],
    *,
    overwrite: bool = False,
    suffix: str = CLEAN_SUFFIX,
    output_dir: str | os.PathLike[str] | None = None,
) -> Result | None:
    """Remove EXIF, GPS, XMP, IPTC, comments and similar data; pixels are not touched.

    Returns ``None`` and writes nothing if the image has no metadata. The
    colour profile, resolution and orientation are kept.
    """
    source = Path(source)
    data = source.read_bytes()
    new_data, removed = remove_metadata(data)
    if not removed:
        return None
    method = f"Removed: {', '.join(removed)}"
    return _save(source, data, new_data, method, overwrite, suffix, output_dir)


def read_metadata(path: str | os.PathLike[str]) -> dict[str, str]:
    """Return title, description, author, copyright, keywords and date, if they are set."""
    return read_tags(Path(path).read_bytes())


def edit_metadata(
    source: str | os.PathLike[str],
    values: Mapping[str, str],
    *,
    overwrite: bool = False,
    suffix: str = EDITED_SUFFIX,
    output_dir: str | os.PathLike[str] | None = None,
) -> Result:
    """Set metadata fields, for example ``{"author": "Name"}``; pixels are not touched.

    Fields that are missing or empty in ``values`` keep their current value.
    """
    source = Path(source)
    values = check_values(values)
    data = source.read_bytes()
    method = f"Edited: {', '.join(values)}"
    return _save(source, data, write_tags(data, values), method, overwrite, suffix, output_dir)


def hash_file(path: str | os.PathLike[str]) -> Hashes:
    """Return the current hashes of a file."""
    return Hashes.of(Path(path).read_bytes())


def group_duplicates(hashes: Mapping[Key, Hashes]) -> list[list[Key]]:
    """Group keys whose files have identical contents; unique files are left out."""
    groups: dict[str, list[Key]] = {}
    for key, value in hashes.items():
        groups.setdefault(value.sha256, []).append(key)
    return [group for group in groups.values() if len(group) > 1]


def collect_files(
    paths: Iterable[str | os.PathLike[str]],
    *,
    recursive: bool = False,
    all_files: bool = False,
) -> list[Path]:
    """Expand files and folders into a de-duplicated list of files.

    The order of ``paths`` is kept; the contents of each folder are sorted.

    Files given explicitly are always included. Files found inside folders
    are included only if they have an image extension, unless ``all_files``.
    """
    found: dict[Path, None] = {}  # dict keeps insertion order and drops duplicates
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            entries = path.rglob("*") if recursive else path.iterdir()
            matches = (
                p for p in entries if p.is_file() and (all_files or p.suffix.lower() in IMAGE_EXTENSIONS)
            )
            for match in sorted(matches):
                found[match] = None
        elif path.is_file():
            found[path] = None
    return list(found)
