"""Turn results into plain rows for JSON output and CSV reports."""

from __future__ import annotations

import csv
import os
from collections.abc import Iterable

from changeimagehash.core import Result

FIELDS = ("source", "output", "method", "md5_before", "md5_after", "sha256_before", "sha256_after")


def result_to_row(result: Result) -> dict[str, str]:
    return {
        "source": str(result.source),
        "output": str(result.output),
        "method": result.method,
        "md5_before": result.before.md5,
        "md5_after": result.after.md5,
        "sha256_before": result.before.sha256,
        "sha256_after": result.after.sha256,
    }


def write_csv(path: str | os.PathLike[str], results: Iterable[Result]) -> None:
    """Save results as CSV; the UTF-8 BOM makes Excel show any file name correctly."""
    with open(path, "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, FIELDS)
        writer.writeheader()
        for result in results:
            row = result_to_row(result)
            # Absolute paths keep the report useful when it is opened elsewhere.
            row["source"] = str(result.source.resolve())
            row["output"] = str(result.output.resolve())
            writer.writerow(row)
