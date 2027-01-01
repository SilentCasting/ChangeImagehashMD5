"""Change Image Hash: give images a new MD5/SHA-256 without changing how they look."""

from changeimagehash.core import (
    Hashes,
    Result,
    change_hash,
    clean_metadata,
    collect_files,
    edit_metadata,
    read_metadata,
    restore_original,
)
from changeimagehash.inspection import inspect_image

__version__ = "1.5.1"

__all__ = [
    "Hashes",
    "Result",
    "__version__",
    "change_hash",
    "clean_metadata",
    "collect_files",
    "edit_metadata",
    "inspect_image",
    "read_metadata",
    "restore_original",
]
