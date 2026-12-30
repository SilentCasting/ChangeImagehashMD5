<div align="center">

<img src="src/changeimagehash/assets/icon.png" width="96" alt="Change Image Hash icon">

# Change Image Hash

**Give any image a brand-new MD5 and SHA-256 hash — without changing a single pixel.**

[![CI](https://github.com/SilentCasting/ChangeImagehashMD5/actions/workflows/ci.yml/badge.svg)](https://github.com/SilentCasting/ChangeImagehashMD5/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/SilentCasting/ChangeImagehashMD5)](https://github.com/SilentCasting/ChangeImagehashMD5/releases/latest)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

English · [Українська](README.uk.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-dark.png">
  <img src="docs/screenshot-light.png" width="820" alt="Change Image Hash app with a list of processed images and their MD5 before and after">
</picture>

</div>

## Why

Many systems recognise files by their checksum: upload services, caches, backup
and deduplication tools. Two copies of the same picture always have the same
MD5, so they are treated as one file. Change Image Hash makes each copy
byte-unique while it still **looks exactly the same**.

Typical uses:

- testing upload pipelines, CDNs and dedup logic with "different" files;
- busting caches that key on the file hash;
- keeping several independent copies of one image.

## Features

- 🖱️ **Drag & drop** files or whole folders into the window
- 📦 **Batch processing**, including subfolders
- 🔍 **MD5 before / after** table; double-click to copy, right-click for SHA-256
- 🧹 **Remove metadata**: GPS, camera, author, editing history, comments and more, without re-encoding
- 🏷️ **Edit metadata**: title, description, author, copyright, keywords and date, for one or many files
- 🔍 **Inspect**: looks for signs of AI generation, editing (Photoshop and others) and messengers
- 🎯 **Custom MD5 prefix**: get a hash that starts with `c0de`, `beef` or any other hex text
- ↩️ **Restore originals**: undo a change and get the exact original bytes back
- 👻 **No-marker mode**: leave out the app's marker if you don't need to restore
- 🧬 **Many copies at once**: up to 50 unique copies of each file in one click
- 👯 **Duplicate finder**: see which files in the list are identical
- 📊 **CSV reports** that open in Excel
- 🛡️ **Originals stay safe**: a `photo_unique.png` copy is saved by default
- ✅ **Files stay valid**: data goes into proper metadata blocks where possible
- 🖼️ PNG, JPG/JPEG/JFIF, GIF, WEBP, BMP, TIFF, or any file with "All file types"
- 🌗 Light and dark theme
- ⌨️ **Command line tool** for scripts and automation
- 💾 **Portable `.exe`** for Windows; no Python needed

## Download

Grab **`ChangeImageHash.exe`** from the
[latest release](https://github.com/SilentCasting/ChangeImagehashMD5/releases/latest)
and run it. Nothing to install.

> Windows SmartScreen may warn about an unknown publisher because the exe is
> not code-signed. Click **More info → Run anyway**, or build it yourself
> from source (see below).

## Install from source

Requires Python 3.10+.

```bash
git clone https://github.com/SilentCasting/ChangeImagehashMD5.git
cd ChangeImagehashMD5
pip install .
```

This installs two commands: `changeimagehash-gui` (the app) and
`changeimagehash` (the CLI).

## Usage

### Desktop app

```bash
changeimagehash-gui
```

1. Drop images or folders into the window, or use **Add files… / Add folder…**.
2. Choose **Save a copy** (default) or **Overwrite original**.
3. Click **Change hashes**.
4. Click **Stop** if you want to end a long run early.
5. Double-click a row to copy the new MD5. Right-click for the new SHA-256,
   the old MD5, **Show in folder** and **Remove from list**.

Optional extras:

- **MD5 starts with**: up to 5 characters from `0-9` and `a-f`. Four take a
  fraction of a second per file, five usually a few seconds.
- **Copies of each file**: how many unique copies to save.
- **No marker**: adds only random text, without the app's name or a checksum.
  Such files cannot be restored, so keep the originals.
- **Find duplicates**: marks identical files as `Same #1`, `Same #2`, …
- **Inspect**: shows signs of AI, editing and messengers without changing the files.
- **Edit metadata…**: shows the current values and saves a `photo_edited.jpg` copy
  with your changes. Empty fields keep their current value.
- **Remove metadata**: saves a `photo_clean.jpg` copy without metadata. Select a
  finished row to see what was removed. Files without metadata are skipped.
- **Restore originals**: add files changed earlier and click it to undo the change.
- **Save report…**: exports all results to CSV.

You can also drop files onto `ChangeImageHash.exe` itself to open them in the app.

### Command line

```bash
# Save photo_unique.png next to photo.png
changeimagehash photo.png

# Every image in a folder and its subfolders, copies go to ./out
changeimagehash ./pictures -r -o ./out

# Modify the originals in place
changeimagehash *.jpg --overwrite

# 10 different copies, every MD5 starts with c0de
changeimagehash photo.png -n 10 --md5-prefix c0de

# Get the original file back
changeimagehash photo_unique.png --restore

# Remove GPS, camera data, comments, ... and save photo_clean.jpg
changeimagehash photo.jpg --strip-metadata

# Show and set metadata, saves photo_edited.jpg
changeimagehash photo.jpg --show-meta
changeimagehash photo.jpg --set-meta author="Your Name" --set-meta keywords="sea, sunset"

# Look for signs of AI, editing and messengers
changeimagehash photo.jpg --inspect

# List identical files without changing anything
changeimagehash ./pictures -r --find-duplicates

# Save the results for Excel
changeimagehash ./pictures --report hashes.csv

# Machine-readable output
changeimagehash photo.png --json
```

```text
photo.png -> photo_unique.png  [PNG text chunk]
    MD5     d227449bf4070a982e50c6d58f00875a -> 5135ad83f604466fc6125987fa1b635a
    SHA-256 4ca98f2081fb7384ce9db79889cdbe3c8c1a8c68e5c1d9f4993e9385495a52f6 -> 77314646119172aef74b5e827f138bb796b169a8cc6f814ae1ac3ed9bffe9f02

Done: 1 changed, 0 failed.
```

| Option | Description |
| --- | --- |
| `--md5-prefix HEX` | Find an MD5 that starts with these characters (up to 5) |
| `-n, --copies N` | Save `N` copies of each file, each with its own hash |
| `--no-marker` | Leave out the app's marker; such files cannot be restored |
| `--restore` | Undo an earlier change and get the original bytes back |
| `--strip-metadata` | Remove metadata instead of changing the hash |
| `--set-meta FIELD=VALUE` | Set a metadata field; can be repeated |
| `--inspect` | Only look for signs of AI generation, editing and messengers |
| `--show-meta` | Only show the metadata fields |
| `--find-duplicates` | Only list identical files |
| `--report FILE` | Save the results to a CSV file |
| `--overwrite` | Modify the original files instead of saving copies |
| `-o, --output-dir DIR` | Save copies into `DIR` |
| `--suffix TEXT` | Suffix for copies (default `_unique`, `_restored` with `--restore`, `_clean` with `--strip-metadata`, `_edited` with `--set-meta`) |
| `-r, --recursive` | Include images in subfolders |
| `--all-files` | Process every file in folders, not just images |
| `--json` | Print results as JSON |

Exit codes: `0` success, `1` some files failed, `2` nothing to do or bad arguments.

### As a library

```python
from changeimagehash import change_hash, restore_original

result = change_hash("photo.png", md5_prefix="c0de")
print(result.output, result.before.md5, "->", result.after.md5)

restore_original(result.output)  # writes photo_unique_restored.png
```

## How it works

A short marker with 32 hex characters that differ every time is written into the file in a place that image
viewers skip, so the pixels never change but the bytes (and the hash) do.

| Format | Where the random data goes | File stays spec-valid |
| --- | --- | :---: |
| PNG | A `tEXt` chunk named `ChangeImageHash` (`Comment` without a marker), right before `IEND` | ✅ |
| JPEG | A `COM` comment segment, after the JFIF/EXIF headers | ✅ |
| GIF | A comment extension before the trailer (GIF87a is upgraded to 89a) | ✅ |
| WEBP, BMP, TIFF, other | Appended after the end of the image data | Decoders ignore it |

For a custom MD5 prefix the app tries different values until the hash
matches. JPEG files then get the data appended instead of a comment, because
that makes the search fast.

The marker also stores a CRC-32 checksum of the original file. **Restore**
removes the marker and saves the result only if the checksum matches, so a
file that was edited or re-compressed later is refused. Files changed by
version 1.0.0 have no such marker and cannot be restored.

Every run uses new random data, so the same image processed twice gets two
different hashes. EXIF and other metadata are kept.

> **Note:** the marker is not hidden. Anyone who looks inside the file can see
> that this app changed it, and copies of one image share the same checksum.
> With `--no-marker` neither is stored, but the 32 random characters are still there.

> **Note:** this changes *cryptographic* hashes (MD5, SHA-1, SHA-256, …).
> It does not change *perceptual* hashes (pHash, dHash) or anything that
> compares the picture itself, because the picture is identical by design.

## Removing metadata

| Format | What is removed |
| --- | --- |
| JPEG | EXIF with GPS and thumbnail, XMP, IPTC, Photoshop data, Content Credentials, comments, data after the image |
| PNG | EXIF, text chunks (including AI prompts), XMP, date, Content Credentials, data after the image |
| WEBP | EXIF, XMP, Content Credentials, data after the image |
| GIF | Comments, XMP, data after the image |
| TIFF | EXIF, GPS, map location, XMP, IPTC, Photoshop data, text fields such as author and software |
| BMP | BMP has no metadata; only the marker of this app is removed |

The image is never re-encoded, so the pixels stay identical. The colour
profile, resolution (DPI), animation settings and orientation are kept,
because they affect how the image looks or prints.

- Removed metadata **cannot be restored**, so keep the originals.
- Extra images hidden inside a photo, such as the HDR layer or depth map of
  some phones, are removed too. The main photo does not change.
- Anything visible in the picture, invisible watermarks in the pixels and the
  file name are not metadata and stay as they are.
- Damaged or cut-off files are refused instead of being changed.

## Editing metadata

Fields: `title`, `description`, `author`, `copyright`, `keywords` (separated by
commas) and `date` (`2026-12-31` or `2026-12-31 18:30`). Any language works.

- JPEG, PNG, WEBP and TIFF store the values as XMP and EXIF, so both Windows
  Explorer and photo editors can show them. Explorer shows fewer fields for PNG.
- GIF stores them as XMP only, which many programs do not show. BMP cannot hold
  metadata.
- Pixels are not touched and all other metadata is kept. Old values of changed
  fields are removed from the file, also from IPTC in JPEG and text in PNG.
- To empty a field, use **Remove metadata** and then set the others again.
- **Restore originals** cannot undo an edit, so keep the originals.

## Inspecting images

The check reads the file name, metadata and file structure. It does not analyse
the picture itself, and nothing is uploaded.

| Question | What it looks for |
| --- | --- |
| AI-generated? | Content Credentials (C2PA) and XMP labels, Stable Diffusion, ComfyUI, NovelAI and InvokeAI settings, names of AI tools, AIGC labels |
| Edited? | Names of editors such as Photoshop, Lightroom or GIMP, XMP history, "Save for Web", Photoshop layers |
| Messenger? | The Facebook and Instagram mark, file names typical for Telegram, WhatsApp, Signal, Viber, Messenger and WeChat, typical sizes without metadata |

Every sign is `strong` (a mark that says so directly), `possible` or `weak`.

**These are clues, not proof.** Metadata can be faked, and messengers, websites
and screenshots usually remove it, so "no signs found" does not mean that an image
is original or not made by AI. Signatures of Content Credentials are not verified,
and invisible watermarks such as SynthID cannot be detected.

## Development

```bash
python -m venv .venv
.venv\Scripts\activate          # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev,build]"

pytest                          # run the tests
ruff check . && ruff format .   # lint and format
python packaging/build_exe.py   # build dist/ChangeImageHash.exe
```

The tests generate real images in every format, change their hashes and
check with Pillow that every pixel is still identical.

### Releasing

Bump `__version__` in `src/changeimagehash/__init__.py`, update
`CHANGELOG.md`, then push a tag:

```bash
git tag v1.1.0
git push origin v1.1.0
```

GitHub Actions runs the tests, builds the exe and publishes the release.

### Project layout

```text
src/changeimagehash/
├── formats.py   # format detection, inserting and removing the marker
├── core.py      # change_hash(), restore_original(), prefix search, safe writes
├── metadata.py  # removing metadata, format by format
├── inspection.py # signs of AI, editing and messengers
├── tags.py      # reading and editing metadata fields
├── report.py    # JSON rows and CSV reports
├── cli.py       # command line interface
├── gui.py       # CustomTkinter desktop app
└── assets/      # app icon
tests/           # pytest suite
packaging/       # PyInstaller build script
```

## License

[MIT](LICENSE) © SilentCasting
