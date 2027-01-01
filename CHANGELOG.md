# Changelog

## [1.5.1] - 2027-01-01

### Fixed
- The "Inspection" and "Edit metadata" windows now show the icon of the app.
- Clearer message when every file in the list is already done.

## [1.5.0] - 2026-12-31

### Added
- Inspect images for signs of AI generation, editing and messengers, with a
  strength for every sign (`--inspect`). Files are not changed or uploaded.

## [1.4.0] - 2026-12-31

### Added
- Edit metadata: title, description, author, copyright, keywords and date, for
  one or many files at once (`--set-meta`, `--show-meta`).

### Fixed
- Changing the hash of phone photos with extra images (HDR layer, depth map)
  could make those images unreachable. The main picture was never affected.
- The command line tool no longer fails when the console cannot show a character.

## [1.3.0] - 2026-12-30

### Added
- Remove metadata (`--strip-metadata`): EXIF, GPS, XMP, IPTC, comments, text
  fields and thumbnails, without re-encoding the image. The colour profile,
  resolution and orientation are kept.
- Selecting a finished row in the app shows how the file was changed.

## [1.2.0] - 2026-12-24

### Added
- No-marker mode (`--no-marker`): only random text is added, without the app's
  name or a checksum of the original. Such files cannot be restored.

## [1.1.0] - 2026-12-24

### Added
- Custom MD5 prefix: get a hash that starts with up to 5 characters of your
  choice (`--md5-prefix`).
- Restore originals: undo a change and get the exact original bytes back,
  verified with a checksum (`--restore`).
- Several unique copies of each file in one run (`--copies`).
- Duplicate finder (`--find-duplicates`).
- CSV reports (`--report`).
- A Stop button for long runs in the app.

### Changed
- Changing a file again replaces the earlier marker, so files no longer grow.
- Files that are already finished can be added to the list again.

## [1.0.0] - 2026-10-12

Complete rewrite of the original 2022 script into a full app.

### Added
- Desktop app built with CustomTkinter: light/dark theme, drag & drop,
  batch processing of files and folders, MD5 before/after table, copy hashes
  to the clipboard, "Show in folder".
- Command line tool `changeimagehash` with `--overwrite`, `--output-dir`,
  `--recursive`, `--all-files` and `--json`.
- Format-aware changes that keep files valid: PNG text chunk, JPEG comment,
  GIF comment. WEBP, BMP, TIFF and other files get bytes appended.
- Support for PNG, JPG/JPEG/JFIF, GIF, WEBP, BMP and TIFF (and any file with
  "All file types").
- Tests, CI on Windows and Linux, and a ready-to-run `.exe` on every release.

### Changed
- The original file is now left untouched by default; a `_unique` copy is
  saved next to it. Overwriting is opt-in.

## [0.1.0] - 2022-02-21

- First version: a tkinter button that appended random digits to a PNG/GIF.
