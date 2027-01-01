"""Desktop app: drop images in, get copies with a brand-new MD5 out."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

import customtkinter as ctk

from changeimagehash import __version__
from changeimagehash.core import (
    IMAGE_EXTENSIONS,
    METHOD_RESTORED,
    Hashes,
    Result,
    change_hash,
    check_prefix,
    clean_metadata,
    collect_files,
    edit_metadata,
    group_duplicates,
    hash_file,
    read_metadata,
    restore_original,
)
from changeimagehash.inspection import CATEGORIES, NO_SIGNS, Inspection, inspect_image
from changeimagehash.report import write_csv
from changeimagehash.tags import FIELDS, check_values

try:  # Drag & drop is optional: the app still works without tkinterdnd2.
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:
    TkinterDnD = None

ASSETS = Path(__file__).parent / "assets"

# Table colours for each appearance mode: (background, text, selection, heading).
TABLE_COLORS = {
    "Light": ("#ffffff", "#1f2328", "#cfe3ff", "#eef1f5"),
    "Dark": ("#24272b", "#e6e6e6", "#1f538d", "#2f3338"),
}
STATUS_PENDING, STATUS_DONE, STATUS_RESTORED, STATUS_ERROR = "Pending", "Done", "Restored", "Error"
STATUS_CLEANED, STATUS_NO_METADATA, STATUS_EDITED = "Cleaned", "No metadata", "Edited"
TAG_DUPLICATE = "duplicate"
COPY_CHOICES = ["1", "2", "3", "5", "10", "25", "50"]

# A job turns one file into a Result (change, restore, clean, edit), None if there
# was nothing to clean, or only reads something from it without changing it.
Job = tuple[str, Path]
Action = Callable[[Path], "Result | Hashes | Inspection | dict[str, str] | None"]

# Mixing in DnDWrapper gives the CTk window the drop_target_register() API.
_BASES = (ctk.CTk, TkinterDnD.DnDWrapper) if TkinterDnD else (ctk.CTk,)


def _set_icon(window: ctk.CTk | ctk.CTkToplevel) -> None:
    icon = ASSETS / "icon.ico"
    if sys.platform == "win32" and icon.exists():
        # CustomTkinter sets its own icon ~200 ms after start; ours must come later.
        window.after(300, lambda: window.iconbitmap(str(icon)))


class App(*_BASES):
    def __init__(self, initial_paths: Sequence[str] = ()) -> None:
        super().__init__()
        self.title("Change Image Hash")
        self.geometry("1020x680")
        self.minsize(900, 540)
        _set_icon(self)

        self.dnd_enabled = self._init_dnd()
        self.paths: dict[str, Path] = {}  # table row id -> file
        self.results: dict[str, Result] = {}  # table row id -> finished result
        self.events: queue.Queue[tuple[str, str, object]] = queue.Queue()
        self.stop_requested = threading.Event()
        self.busy = False

        self.save_mode = tk.StringVar(value="Save a copy")
        self.recursive = tk.BooleanVar(value=True)
        self.all_files = tk.BooleanVar(value=False)
        self.copies = tk.StringVar(value="1")
        self.no_marker = tk.BooleanVar(value=False)

        self._build_header()
        self._build_drop_zone()
        self._build_options()
        # The footer is packed before the table so the table shrinks first
        # when the window gets small, instead of pushing the footer away.
        self._build_footer()
        self._build_table()
        self._style_table()

        if initial_paths:
            self.add_paths(initial_paths)

    # ----------------------------------------------------------------- setup

    def _init_dnd(self) -> bool:
        """Load the tkdnd Tcl extension; return False if it is unavailable."""
        if TkinterDnD is None:
            return False
        try:
            self.TkdndVersion = TkinterDnD._require(self)
        except (RuntimeError, tk.TclError):
            return False
        return True

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(16, 8))

        titles = ctk.CTkFrame(header, fg_color="transparent")
        titles.pack(side="left")
        ctk.CTkLabel(titles, text="Change Image Hash", font=ctk.CTkFont(size=22, weight="bold")).pack(
            anchor="w"
        )
        ctk.CTkLabel(
            titles,
            text="New MD5 and SHA-256 for your images. The pictures stay exactly the same.",
            text_color=("gray35", "gray65"),
        ).pack(anchor="w")

        theme = ctk.CTkOptionMenu(
            header, values=["System", "Light", "Dark"], width=110, command=self._change_theme
        )
        theme.set("System")
        theme.pack(side="right")

    def _build_drop_zone(self) -> None:
        zone = ctk.CTkFrame(self, border_width=2, border_color=("gray75", "gray30"), corner_radius=12)
        zone.pack(fill="x", padx=20, pady=8)

        hint = "Drop images or folders here" if self.dnd_enabled else "Add images or folders"
        ctk.CTkLabel(zone, text=hint, font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(16, 2))
        formats = ", ".join(sorted(ext.lstrip(".").upper() for ext in IMAGE_EXTENSIONS))
        ctk.CTkLabel(zone, text=formats, text_color=("gray40", "gray60")).pack()

        buttons = ctk.CTkFrame(zone, fg_color="transparent")
        buttons.pack(pady=(10, 16))
        ctk.CTkButton(buttons, text="Add files…", width=130, command=self._pick_files).pack(
            side="left", padx=6
        )
        ctk.CTkButton(buttons, text="Add folder…", width=130, command=self._pick_folder).pack(
            side="left", padx=6
        )

        if self.dnd_enabled:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", self._on_drop)

    def _build_options(self) -> None:
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(4, 8))
        ctk.CTkSegmentedButton(
            row, values=["Save a copy", "Overwrite original"], variable=self.save_mode
        ).pack(side="left")
        ctk.CTkCheckBox(row, text="Include subfolders", variable=self.recursive).pack(
            side="left", padx=(20, 0)
        )
        ctk.CTkCheckBox(row, text="All file types", variable=self.all_files).pack(side="left", padx=(16, 0))
        self.clean_button = self._secondary_button(row, "Remove metadata", self.clean)
        self.clean_button.pack(side="right")
        self.edit_button = self._secondary_button(row, "Edit metadata…", self.edit)
        self.edit_button.pack(side="right", padx=8)
        self.inspect_button = self._secondary_button(row, "Inspect", self.inspect)
        self.inspect_button.pack(side="right")

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(0, 8))
        ctk.CTkLabel(row, text="MD5 starts with").pack(side="left")
        # No textvariable here: CTkEntry hides its placeholder when one is set.
        self.prefix_entry = ctk.CTkEntry(row, width=90, placeholder_text="e.g. c0de")
        self.prefix_entry.pack(side="left", padx=(8, 20))
        ctk.CTkLabel(row, text="Copies of each file").pack(side="left")
        ctk.CTkOptionMenu(row, values=COPY_CHOICES, variable=self.copies, width=70).pack(
            side="left", padx=(8, 0)
        )
        ctk.CTkCheckBox(row, text="No marker (can't be restored)", variable=self.no_marker).pack(
            side="left", padx=(20, 0)
        )
        self.report_button = self._secondary_button(row, "Save report…", self._save_report)
        self.report_button.pack(side="right")
        self.duplicates_button = self._secondary_button(row, "Find duplicates", self.find_duplicates)
        self.duplicates_button.pack(side="right", padx=8)

    def _secondary_button(self, parent: tk.Misc, text: str, command: Callable[[], None]) -> ctk.CTkButton:
        """An outlined button, for everything except the main action."""
        return ctk.CTkButton(
            parent,
            text=text,
            width=110,
            fg_color="transparent",
            border_width=1,
            text_color=("gray10", "gray90"),
            hover_color=("gray80", "gray30"),
            command=command,
        )

    def _build_table(self) -> None:
        frame = ctk.CTkFrame(self, corner_radius=12)
        frame.pack(fill="both", expand=True, padx=20, pady=4)

        columns = ("file", "status", "old", "new")
        self.table = ttk.Treeview(frame, columns=columns, show="headings", selectmode="extended")
        for column, title, width, stretch in (
            ("file", "File", 260, True),
            ("status", "Status", 110, False),
            ("old", "MD5 before", 260, False),
            ("new", "MD5 after", 260, False),
        ):
            self.table.heading(column, text=title, anchor="w")
            self.table.column(column, width=width, minwidth=60, stretch=stretch, anchor="w")
        self.table.tag_configure(STATUS_ERROR, foreground="#e5534b")
        self.table.tag_configure(TAG_DUPLICATE, foreground="#c98a1b")

        scrollbar = ctk.CTkScrollbar(frame, command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        scrollbar.pack(side="right", fill="y", padx=4, pady=8)

        self.menu = tk.Menu(self, tearoff=False)
        self.menu.add_command(label="Copy new MD5", command=lambda: self._copy("new_md5"))
        self.menu.add_command(label="Copy new SHA-256", command=lambda: self._copy("new_sha256"))
        self.menu.add_command(label="Copy old MD5", command=lambda: self._copy("old_md5"))
        self.menu.add_separator()
        self.menu.add_command(label="Show in folder", command=self._show_in_folder)
        self.menu.add_command(label="Remove from list", command=self._remove_selected)
        self.table.bind("<Button-3>", self._open_menu)
        self.table.bind("<Double-1>", lambda _e: self._copy("new_md5"))
        self.table.bind("<<TreeviewSelect>>", self._show_details)
        self.table.bind("<Delete>", lambda _e: self._remove_selected())

    def _build_footer(self) -> None:
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(side="bottom", fill="x", padx=20, pady=(8, 16))

        self.progress = ctk.CTkProgressBar(footer, width=140)
        self.progress.set(0)
        self.progress.pack(side="left")
        self.status = ctk.CTkLabel(footer, text=self._idle_text(), text_color=("gray35", "gray65"))
        self.status.pack(side="left", padx=12)

        self.start_button = ctk.CTkButton(
            footer, text="Change hashes", width=150, font=ctk.CTkFont(weight="bold"), command=self.start
        )
        self.start_button.pack(side="right")
        self.restore_button = self._secondary_button(footer, "Restore originals", self.restore)
        self.restore_button.pack(side="right", padx=8)
        self.clear_button = self._secondary_button(footer, "Clear list", self.clear)
        self.clear_button.pack(side="right")

    # ---------------------------------------------------------------- theming

    def _change_theme(self, mode: str) -> None:
        ctk.set_appearance_mode(mode)
        self._style_table()

    def _style_table(self) -> None:
        """ttk widgets ignore CustomTkinter themes, so colour the table by hand."""
        background, text, selected, heading = TABLE_COLORS[ctk.get_appearance_mode()]
        scaling = ctk.ScalingTracker.get_window_scaling(self)
        style = ttk.Style(self)
        style.theme_use("clam")
        # Drop the default 1px frame around the rows; the CTkFrame is the border.
        style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        style.configure(
            "Treeview",
            background=background,
            fieldbackground=background,
            foreground=text,
            rowheight=int(28 * scaling),
            borderwidth=0,
            font=("Consolas", 10),
        )
        style.map("Treeview", background=[("selected", selected)], foreground=[("selected", text)])
        style.configure(
            "Treeview.Heading",
            background=heading,
            foreground=text,
            relief="flat",
            font=("Segoe UI", 10, "bold"),
        )
        style.map("Treeview.Heading", background=[("active", heading)])

    # ------------------------------------------------------------ adding files

    def _pick_files(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in sorted(IMAGE_EXTENSIONS))
        chosen = filedialog.askopenfilenames(
            parent=self, title="Choose images", filetypes=[("Images", patterns), ("All files", "*.*")]
        )
        self.add_paths(chosen)

    def _pick_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self, title="Choose a folder")
        if folder:
            self.add_paths([folder])

    def _on_drop(self, event: tk.Event) -> None:
        # Paths with spaces arrive wrapped in {braces}; splitlist unwraps them.
        self.add_paths(self.tk.splitlist(event.data))

    def add_paths(self, raw_paths: Iterable[str]) -> None:
        files = collect_files(raw_paths, recursive=self.recursive.get(), all_files=self.all_files.get())
        # Finished files may be added again, for example to restore them.
        known = {path.resolve() for row, path in self.paths.items() if row not in self.results}
        added = 0
        for path in files:
            if path.resolve() in known:
                continue
            row = self.table.insert("", "end", values=(path.name, STATUS_PENDING, "", ""))
            self.paths[row] = path
            added += 1
        self._set_status(f"Added {added} file(s). " + self._idle_text())

    # -------------------------------------------------------------- processing

    def start(self) -> None:
        """Change the hash of every pending file, or stop if already running."""
        if self.busy:
            self.stop_requested.set()
            self._set_status("Stopping after the current file…")
            return
        overwrite = self._overwrite()
        marker = not self.no_marker.get()
        copies = int(self.copies.get())
        try:
            prefix = check_prefix(self.prefix_entry.get())
        except ValueError as exc:
            self._set_status(f"{exc}.")
            return
        if overwrite and copies > 1:
            self._set_status("Several copies only work with “Save a copy”.")
            return

        # Extra copies of a file are handled as separate jobs for the same row.
        jobs = [job for job in self._pending() for _ in range(copies)]
        if self._confirm(jobs, overwrite, restorable=marker):
            self._run(
                jobs,
                lambda path: change_hash(path, overwrite=overwrite, md5_prefix=prefix, marker=marker),
            )

    def restore(self) -> None:
        """Turn pending files that this app changed earlier back into the originals."""
        overwrite = self._overwrite()
        jobs = self._pending()
        if self._confirm(jobs, overwrite):
            self._run(jobs, lambda path: restore_original(path, overwrite=overwrite))

    def clean(self) -> None:
        """Remove metadata such as EXIF, GPS and comments from pending files."""
        overwrite = self._overwrite()
        jobs = self._pending()
        if self._confirm(jobs, overwrite, restorable=False):
            self._run(jobs, lambda path: clean_metadata(path, overwrite=overwrite))

    def edit(self) -> None:
        """Read the metadata of pending files, then open a form to change it."""
        found: dict[str, dict[str, str]] = {}
        jobs = self._pending()
        if self._confirm(jobs, overwrite=False):
            self._run(jobs, read_metadata, found, lambda: self._open_editor(found))

    def _open_editor(self, found: dict[str, dict[str, str]]) -> None:
        # Files that cannot hold metadata are already marked with an error.
        jobs = [(row, self.paths[row]) for row in found]
        if jobs:
            MetadataDialog(self, list(found.values()), lambda values: self._apply_metadata(jobs, values))

    def _apply_metadata(self, jobs: list[Job], values: dict[str, str]) -> None:
        overwrite = self._overwrite()
        if self._confirm(jobs, overwrite, restorable=False):
            self._run(jobs, lambda path: edit_metadata(path, values, overwrite=overwrite))

    def inspect(self) -> None:
        """Look for signs of AI, editing and messengers in pending files."""
        found: dict[str, Inspection] = {}
        jobs = self._pending()
        if self._confirm(jobs, overwrite=False):
            self._run(jobs, inspect_image, found, lambda: self._show_inspections(found))

    def _show_inspections(self, found: dict[str, Inspection]) -> None:
        # Files that cannot be inspected are already marked with an error.
        if found:
            InspectionWindow(self, [(self.paths[row].name, result) for row, result in found.items()])

    def find_duplicates(self) -> None:
        """Mark pending files that have exactly the same contents."""
        hashes: dict[str, Hashes] = {}
        jobs = self._pending()
        if self._confirm(jobs, overwrite=False):
            self._run(jobs, hash_file, hashes, lambda: self._mark_duplicates(hashes))

    def _pending(self) -> list[Job]:
        return [(row, path) for row, path in self.paths.items() if row not in self.results]

    def _overwrite(self) -> bool:
        return self.save_mode.get() == "Overwrite original"

    def _confirm(self, jobs: list[Job], overwrite: bool, restorable: bool = True) -> bool:
        if not jobs:
            if self.paths:
                self._set_status("All files are done. Clear the list to add them again.")
            else:
                self._set_status("Nothing to do: add some images first.")
            return False
        question = f"{len(jobs)} file(s) will be modified in place. Continue?"
        if not restorable:
            question = f"This cannot be undone.\n\n{question}"
        return not overwrite or messagebox.askyesno("Overwrite files?", question, parent=self)

    def _run(
        self,
        jobs: list[Job],
        action: Action,
        collected: dict[str, Any] | None = None,
        on_finish: Callable[[], None] | None = None,
    ) -> None:
        """Run ``action`` for every job in the background and show the results.

        Actions that only read files put what they found into ``collected``.
        """
        self._set_busy(True)
        self.progress.set(0)
        self.stop_requested.clear()
        threading.Thread(target=self._work, args=(jobs, action), daemon=True).start()
        self.after(50, self._poll, len(jobs), 0, {} if collected is None else collected, on_finish)

    def _work(self, jobs: list[Job], action: Action) -> None:
        """Runs in a background thread so the window never freezes."""
        for row, path in jobs:
            if self.stop_requested.is_set():
                break
            try:
                self.events.put(("ok", row, action(path)))
            except Exception as exc:  # one bad file must not stop the rest
                self.events.put(("error", row, str(exc)))
        self.events.put(("end", "", None))

    def _poll(
        self,
        total: int,
        finished: int,
        collected: dict[str, Any],
        on_finish: Callable[[], None] | None,
    ) -> None:
        """Apply results from the worker thread; Tk may only be touched here."""
        while True:
            try:
                kind, row, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "end":
                self._set_busy(False)
                stopped = self.stop_requested.is_set() and finished < total
                self._set_status(f"{'Stopped' if stopped else 'Finished'}: {finished} of {total}.")
                if on_finish and not stopped:
                    on_finish()
                return
            finished += 1
            if isinstance(value, (Hashes, Inspection, dict)):
                collected[row] = value
            else:
                self._show_outcome(row, value)
            self.progress.set(finished / total)
            if not self.stop_requested.is_set():
                self._set_status(f"Processing {finished}/{total}…")
        self.after(50, self._poll, total, finished, collected, on_finish)

    def _show_outcome(self, row: str, value: Result | str | None) -> None:
        """Show a result or an error message; extra copies get a row of their own."""
        path = self.paths[row]
        if row in self.results:
            row = self.table.insert("", "end")
            self.paths[row] = path
        if isinstance(value, Result):
            self.results[row] = value
            status = STATUS_DONE
            if value.method == METHOD_RESTORED:
                status = STATUS_RESTORED
            elif value.method.startswith("Removed:"):
                status = STATUS_CLEANED
            elif value.method.startswith("Edited:"):
                status = STATUS_EDITED
            values = (value.output.name, status, value.before.md5, value.after.md5)
            self.table.item(row, values=values, tags=())
        elif value is None:
            self.table.item(row, values=(path.name, STATUS_NO_METADATA, "", ""), tags=())
        else:
            self.table.item(row, values=(path.name, STATUS_ERROR, value, ""), tags=(STATUS_ERROR,))

    def _mark_duplicates(self, hashes: dict[str, Hashes]) -> None:
        for row, value in hashes.items():
            self.table.item(row, values=(self.paths[row].name, STATUS_PENDING, value.md5, ""), tags=())
        groups = group_duplicates(hashes)
        for number, group in enumerate(groups, start=1):
            for row in group:
                self.table.set(row, "status", f"Same #{number}")
                self.table.item(row, tags=(TAG_DUPLICATE,))
        if groups:
            count = sum(len(group) for group in groups)
            self._set_status(f"{count} files share {len(groups)} hash(es).")
        else:
            self._set_status("No duplicates: every file is unique.")

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.start_button.configure(text="Stop" if busy else "Change hashes")
        for button in (
            self.clear_button,
            self.restore_button,
            self.clean_button,
            self.edit_button,
            self.inspect_button,
            self.duplicates_button,
            self.report_button,
        ):
            button.configure(state="disabled" if busy else "normal")

    def _save_report(self) -> None:
        if not self.results:
            self._set_status("Nothing to report yet: change some hashes first.")
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Save report",
            initialfile="hash-report.csv",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
        )
        if path:
            try:
                write_csv(path, self.results.values())
            except OSError as exc:
                self._set_status(f"Could not save the report: {exc}")
            else:
                self._set_status(f"Saved {len(self.results)} result(s) to {Path(path).name}.")

    # ------------------------------------------------------------ row actions

    def _open_menu(self, event: tk.Event) -> None:
        row = self.table.identify_row(event.y)
        if row:
            if row not in self.table.selection():
                self.table.selection_set(row)
            self.menu.tk_popup(event.x_root, event.y_root)

    def _show_details(self, _event: tk.Event) -> None:
        """Show how the selected file was changed, for example which metadata was removed."""
        selection = self.table.selection()
        if not self.busy and len(selection) == 1 and selection[0] in self.results:
            self._set_status(self.results[selection[0]].method)

    def _copy(self, field: str) -> None:
        values = []
        for row in self.table.selection():
            result = self.results.get(row)
            if result:
                values.append(
                    {
                        "new_md5": result.after.md5,
                        "new_sha256": result.after.sha256,
                        "old_md5": result.before.md5,
                    }[field]
                )
        if values:
            self.clipboard_clear()
            self.clipboard_append("\n".join(values))
            self._set_status(f"Copied {len(values)} hash(es) to the clipboard.")

    def _show_in_folder(self) -> None:
        selection = self.table.selection()
        if not selection:
            return
        row = selection[0]
        path = self.results[row].output if row in self.results else self.paths[row]
        if sys.platform == "win32":
            subprocess.run(["explorer", "/select,", str(path)], check=False)
        elif sys.platform == "darwin":
            subprocess.run(["open", "-R", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path.parent)], check=False)

    def _remove_selected(self) -> None:
        if self.busy:
            return
        for row in self.table.selection():
            self.table.delete(row)
            self.paths.pop(row, None)
            self.results.pop(row, None)
        self._set_status(self._idle_text())

    def clear(self) -> None:
        self.table.delete(*self.table.get_children())
        self.paths.clear()
        self.results.clear()
        self.progress.set(0)
        self._set_status(self._idle_text())

    def _idle_text(self) -> str:
        count = len(getattr(self, "paths", {}))
        return f"{count} file(s) in the list · v{__version__}"

    def _set_status(self, text: str) -> None:
        self.status.configure(text=text)


class MetadataDialog(ctk.CTkToplevel):
    """A form with the common metadata fields of one or more files."""

    HINTS = {"keywords": "separated by commas", "date": "2026-12-31 or 2026-12-31 18:30"}

    def __init__(
        self, app: App, current: list[dict[str, str]], on_save: Callable[[dict[str, str]], None]
    ) -> None:
        super().__init__(app)
        self.on_save = on_save
        self.title("Edit metadata")
        self.geometry("560x330")
        self.resizable(True, False)
        self.transient(app)
        _set_icon(self)
        self.columnconfigure(1, weight=1)

        self.entries: dict[str, ctk.CTkEntry] = {}
        self.initial: dict[str, str] = {}
        for index, name in enumerate(FIELDS):
            values = {tags.get(name, "") for tags in current}
            # Files with different values get a hint instead of a value.
            self.initial[name] = values.pop() if len(values) == 1 else ""
            hint = "different values" if values else self.HINTS.get(name, "")
            ctk.CTkLabel(self, text=name.capitalize()).grid(
                row=index, column=0, sticky="w", padx=(20, 12), pady=(16 if index == 0 else 5, 5)
            )
            entry = ctk.CTkEntry(self, placeholder_text=hint)
            entry.grid(row=index, column=1, sticky="ew", padx=(0, 20), pady=(16 if index == 0 else 5, 5))
            if self.initial[name]:
                entry.insert(0, self.initial[name])
            self.entries[name] = entry

        note = f"{len(current)} file(s). Empty fields keep their current value."
        self.message = ctk.CTkLabel(self, text=note, text_color=("gray35", "gray65"), wraplength=520)
        self.message.grid(row=len(FIELDS), column=0, columnspan=2, sticky="w", padx=20, pady=(8, 4))
        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=len(FIELDS) + 1, column=0, columnspan=2, sticky="e", padx=20, pady=(4, 16))
        app._secondary_button(buttons, "Cancel", self.destroy).pack(side="left", padx=8)
        ctk.CTkButton(buttons, text="Save", width=110, command=self.save).pack(side="left")
        self.bind("<Return>", lambda _e: self.save())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(100, self._take_focus)

    def _take_focus(self) -> None:
        """Block the main window; this only works once the dialog is visible."""
        if self.winfo_viewable():
            self.grab_set()
            self.focus_set()  # focusing a field would hide its hint
        else:
            self.after(100, self._take_focus)

    def save(self) -> None:
        changed = {
            name: entry.get()
            for name, entry in self.entries.items()
            if entry.get().strip() != self.initial[name].strip()
        }
        try:
            values = check_values(changed)
        except ValueError as exc:
            self.message.configure(text=f"Please check: {exc}.", text_color="#e5534b")
            return
        if not values:
            self.message.configure(text="Nothing was changed yet.", text_color="#e5534b")
            return
        self.destroy()
        self.on_save(values)


class InspectionWindow(ctk.CTkToplevel):
    """Shows what was found in each file, the most interesting files first."""

    def __init__(self, app: App, results: list[tuple[str, Inspection]]) -> None:
        super().__init__(app)
        self.title("Inspection")
        self.geometry("720x480")
        self.minsize(480, 300)
        self.transient(app)
        _set_icon(self)

        ctk.CTkLabel(
            self,
            text="These are clues, not proof. Metadata can be removed or faked, so\n"
            "“no signs found” does not mean that an image is original.",
            justify="left",
            text_color=("gray35", "gray65"),
        ).pack(anchor="w", padx=20, pady=(16, 8))
        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(side="bottom", fill="x", padx=20, pady=(8, 16))
        ctk.CTkButton(buttons, text="Close", width=110, command=self.destroy).pack(side="right")
        app._secondary_button(buttons, "Copy text", self._copy).pack(side="right", padx=8)

        def signs(item: tuple[str, Inspection]) -> int:
            return sum(item[1].verdict(category) != NO_SIGNS for category in CATEGORIES)

        ordered = sorted(results, key=signs, reverse=True)
        self.text = "\n\n".join(f"{name}\n{result.to_text()}" for name, result in ordered)
        box = ctk.CTkTextbox(self, wrap="word")
        box.pack(fill="both", expand=True, padx=20)
        box.tag_config("name", foreground="#3b8ed0")
        for name, result in ordered:
            box.insert("end", f"{name}\n", "name")
            box.insert("end", f"{result.to_text()}\n\n")
        box.configure(state="disabled")
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(100, self.focus_set)

    def _copy(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.text)


def main(argv: Sequence[str] | None = None) -> None:
    """Start the app; any paths passed in (e.g. dropped onto the .exe) are preloaded."""
    if sys.platform == "win32":
        # Show our own icon in the taskbar instead of the generic Python one.
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SilentCasting.ChangeImageHash")
        except (AttributeError, OSError):
            pass
    ctk.set_appearance_mode("System")
    paths = sys.argv[1:] if argv is None else argv
    App(initial_paths=[p for p in paths if os.path.exists(p)]).mainloop()


if __name__ == "__main__":
    main()
