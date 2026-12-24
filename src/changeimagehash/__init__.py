"""Change Image Hash: give images a new MD5/SHA-256 without changing how they look."""

from changeimagehash.core import Hashes, Result, change_hash, collect_files, restore_original

__version__ = "1.2.0"

__all__ = ["Hashes", "Result", "__version__", "change_hash", "collect_files", "restore_original"]
