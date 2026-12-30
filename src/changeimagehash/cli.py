"""Command line interface: ``changeimagehash photo.png ./folder --overwrite``."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from changeimagehash import __version__
from changeimagehash.core import (
    CLEAN_SUFFIX,
    DEFAULT_SUFFIX,
    MAX_PREFIX_LENGTH,
    RESTORED_SUFFIX,
    Result,
    change_hash,
    check_prefix,
    clean_metadata,
    collect_files,
    group_duplicates,
    hash_file,
    restore_original,
)
from changeimagehash.report import result_to_row, write_csv


def _prefix(text: str) -> str:
    try:
        return check_prefix(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise ValueError
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="changeimagehash",
        description=(
            "Give images a new MD5/SHA-256 hash without changing how they look. "
            "By default a copy is saved next to each original."
        ),
    )
    parser.add_argument("paths", nargs="+", metavar="PATH", help="image files or folders")

    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--restore", action="store_true", help="undo an earlier change and get the original bytes back"
    )
    action.add_argument(
        "--strip-metadata",
        action="store_true",
        help="remove EXIF, GPS, XMP, IPTC and comments instead of changing the hash",
    )
    action.add_argument(
        "--find-duplicates", action="store_true", help="only list identical files; nothing is changed"
    )

    parser.add_argument(
        "--md5-prefix",
        type=_prefix,
        default="",
        metavar="HEX",
        help=f"find an MD5 that starts with these characters (up to {MAX_PREFIX_LENGTH}), e.g. c0de",
    )
    parser.add_argument(
        "-n",
        "--copies",
        type=_positive_int,
        default=1,
        metavar="N",
        help="save N copies of each file, every one with its own hash",
    )
    parser.add_argument(
        "--no-marker",
        action="store_true",
        help="do not add the marker of this app; such files cannot be restored",
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="modify the original files instead of saving copies"
    )
    parser.add_argument(
        "--suffix",
        help=f"suffix added to copies (default: {DEFAULT_SUFFIX!r}, "
        f"{RESTORED_SUFFIX!r} with --restore, {CLEAN_SUFFIX!r} with --strip-metadata)",
    )
    parser.add_argument("-o", "--output-dir", metavar="DIR", help="save copies into this folder")
    parser.add_argument("-r", "--recursive", action="store_true", help="include images in subfolders")
    parser.add_argument(
        "--all-files", action="store_true", help="process every file in folders, not just images"
    )
    parser.add_argument("--report", metavar="FILE", help="save the results to a CSV file")
    parser.add_argument("--json", action="store_true", help="print results as JSON")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _check_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Reject option combinations that make no sense (exits with code 2)."""
    if args.overwrite and args.output_dir:
        parser.error("--overwrite and --output-dir cannot be used together")
    if args.overwrite and args.copies > 1:
        parser.error("--overwrite and --copies cannot be used together")
    if (args.restore or args.strip_metadata) and (args.copies > 1 or args.md5_prefix or args.no_marker):
        action = "--restore" if args.restore else "--strip-metadata"
        parser.error(f"{action} cannot be combined with --copies, --md5-prefix or --no-marker")
    if args.find_duplicates and args.report:
        parser.error("--find-duplicates and --report cannot be used together")


def _find_duplicates(files: list[Path], as_json: bool) -> int:
    hashes, failures = {}, 0
    for path in files:
        try:
            hashes[path] = hash_file(path)
        except OSError as exc:
            failures += 1
            print(f"error: {path}: {exc}", file=sys.stderr)

    groups = group_duplicates(hashes)
    if as_json:
        rows = [{"md5": hashes[group[0]].md5, "files": [str(path) for path in group]} for group in groups]
        print(json.dumps(rows, indent=2))
    else:
        for group in groups:
            print(f"{hashes[group[0]].md5}  {len(group)} identical files")
            for path in group:
                print(f"    {path}")
        print(f"\nDone: {len(groups)} group(s) of duplicates in {len(files)} file(s).")
    return 1 if failures else 0


def _print_result(result: Result) -> None:
    print(f"{result.source} -> {result.output}  [{result.method}]")
    print(f"    MD5     {result.before.md5} -> {result.after.md5}")
    print(f"    SHA-256 {result.before.sha256} -> {result.after.sha256}")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the exit code: 0 ok, 1 some files failed, 2 nothing to do."""
    parser = build_parser()
    args = parser.parse_args(argv)
    _check_args(parser, args)

    files = collect_files(args.paths, recursive=args.recursive, all_files=args.all_files)
    if not files:
        print("error: no files found", file=sys.stderr)
        return 2
    if args.find_duplicates:
        return _find_duplicates(files, args.json)

    options = {"overwrite": args.overwrite, "output_dir": args.output_dir}
    if args.suffix is not None:
        options["suffix"] = args.suffix

    results: list[Result] = []
    failures = skipped = 0
    for path in files:
        try:
            for _ in range(args.copies):
                if args.restore:
                    result = restore_original(path, **options)
                elif args.strip_metadata:
                    result = clean_metadata(path, **options)
                    if result is None:
                        skipped += 1
                        if not args.json:
                            print(f"{path}: no metadata found, skipped")
                        continue
                else:
                    result = change_hash(
                        path, md5_prefix=args.md5_prefix, marker=not args.no_marker, **options
                    )
                results.append(result)
                if not args.json:
                    _print_result(result)
        except (OSError, ValueError) as exc:  # includes FormatError and NotRestorableError
            failures += 1
            print(f"error: {path}: {exc}", file=sys.stderr)

    if args.json:
        print(json.dumps([result_to_row(result) for result in results], indent=2))
    else:
        verb = "restored" if args.restore else "cleaned" if args.strip_metadata else "changed"
        no_metadata = f" {skipped} without metadata," if skipped else ""
        print(f"\nDone: {len(results)} {verb},{no_metadata} {failures} failed.")

    if args.report:
        try:
            write_csv(args.report, results)
        except OSError as exc:
            print(f"error: could not save the report: {exc}", file=sys.stderr)
            return 1
    return 1 if failures else 0
