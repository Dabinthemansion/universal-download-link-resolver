"""Download Collections section of the Download Tools page."""

from __future__ import annotations

import logging
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ..collections import CollectionError, CollectionStore, DownloadCollection
from ..download_managers import manager_display_name
from ..resolver import redact_url
from ..theme import font, mono_font
from ..ui_kit import primary_button, secondary_button, section_header, tag
from .base import _safe_export_name, _shorten

log = logging.getLogger(__name__)


class CollectionsMixin:
    # 03 collections -----------------------------------------------------------
    def _build_collections_card(self) -> None:
        c = self.c
        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "03 / DOWNLOAD COLLECTIONS",
            "Group related links under a name and restore them into the queue with their saved "
            "manager and priority. Collections are stored locally. Import and export use JSON "
            "files exported here; imports are validated before saving.",
            wrap=self._wrap_width(100),
        )
        self._track(sub, 100)
        form = ctk.CTkFrame(inner, fg_color="transparent")
        form.pack(fill="x", pady=(6, 0))
        name_row = ctk.CTkFrame(form, fg_color="transparent")
        name_row.pack(fill="x")
        ctk.CTkLabel(
            name_row,
            text="Collection name",
            font=font(11),
            text_color=c["muted"],
            anchor="w",
        ).pack(side="left", padx=(0, 10))
        self._collection_name_var = tk.StringVar(value="")
        self.collection_name_entry = self._entry(
            name_row, self._collection_name_var, width=320, placeholder="For example: Project files"
        )
        self.collection_name_entry.pack(side="left", fill="x", expand=True)
        self.collection_box = self._textbox(form, 86)
        self.collection_box.pack(fill="x", pady=(6, 0))
        if self._collection_text:
            try:
                self.collection_box.insert("1.0", self._collection_text)
            except Exception:
                pass
        self.collection_box.bind("<KeyRelease>", self._remember_collection_text)
        self.collection_box.bind("<FocusOut>", self._remember_collection_text)
        row = self._button_row(form)
        primary_button(row, c, "Save collection", self._on_create_collection, width=138, height=32).pack(
            side="left"
        )
        secondary_button(row, c, "Import JSON", self._on_import_collections, width=112, height=32).pack(
            side="left", padx=(8, 0)
        )
        self.collections_status = self._status_label(inner, "collections")
        self.collections_status.pack(fill="x", pady=(2, 0))
        self.collections_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.collections_frame.pack(fill="x", pady=(4, 0))

    def _remember_collection_text(self, _event: object = None) -> None:
        box = getattr(self, "collection_box", None)
        if box is None:
            return
        try:
            self._collection_text = box.get("1.0", "end-1c")
        except Exception:
            pass

    def _collection_store(self) -> CollectionStore:
        engine = self._engine()
        root = Path(engine.store.root)
        if self._collection_store_obj is None or self._collection_store_obj.root != root:
            self._collection_store_obj = CollectionStore(root)
        return self._collection_store_obj

    def _collections_signature(self, collections: list[DownloadCollection]) -> tuple[object, ...]:
        return tuple(
            (
                collection.id,
                collection.name,
                len(collection.items),
                collection.updated_at,
                tuple(item.url for item in collection.items[:3]),
            )
            for collection in collections
        )

    def _refresh_collections(self, *, force: bool = False, reload: bool = False) -> None:
        frame = getattr(self, "collections_frame", None)
        if frame is None:
            return
        try:
            if not frame.winfo_exists():
                return
        except Exception:
            return
        try:
            store = self._collection_store()
            if reload:
                store.load()
            collections = list(store.collections)
        except Exception:
            log.exception("Collections could not be read")
            collections = []
        signature = self._collections_signature(collections)
        if not force and signature == self._collections_sig:
            return
        self._collections_sig = signature
        c = self.c
        self._clear_dynamic(frame)
        if not collections:
            self._placeholder(
                frame,
                "No saved collections yet. Enter a name and paste links above, then select "
                "Save collection. Use Import JSON to load an exported collection file.",
            )
            return
        for collection in collections:
            row = ctk.CTkFrame(frame, fg_color="transparent")
            row.pack(fill="x", pady=(7, 2))
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x")
            name_text = _shorten(collection.name, 48)
            ctk.CTkLabel(
                top,
                text=name_text,
                font=font(11),
                text_color=c["text"],
                anchor="w",
            ).pack(side="left")
            tag(
                top,
                self.c,
                f"{len(collection.items)} link(s)",
                "neutral",
                height=18,
            ).pack(side="left", padx=(8, 0))
            secondary_button(
                top,
                self.c,
                "Delete",
                lambda cid=collection.id: self._on_delete_collection(cid),
                width=68,
                height=26,
            ).pack(side="right")
            secondary_button(
                top,
                self.c,
                "Export",
                lambda cid=collection.id: self._on_export_collection(cid),
                width=68,
                height=26,
            ).pack(side="right", padx=(0, 6))
            secondary_button(
                top,
                self.c,
                "Queue all",
                lambda cid=collection.id: self._on_restore_collection(cid),
                width=82,
                height=26,
            ).pack(side="right", padx=(0, 6))
            preview_lines = []
            for item in collection.items[:3]:
                piece = _shorten(redact_url(item.url), 88)
                details = []
                if item.manager_id != "auto":
                    details.append(manager_display_name(item.manager_id))
                if item.priority != "Normal":
                    details.append(item.priority)
                if details:
                    piece += f"  ({', '.join(details)})"
                preview_lines.append(piece)
            if len(collection.items) > 3:
                preview_lines.append(f"… and {len(collection.items) - 3} more link(s)")
            if collection.description:
                preview_lines.insert(0, collection.description)
            preview = ctk.CTkLabel(
                row,
                text="\n".join(preview_lines),
                font=mono_font(9),
                text_color=self.c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=self._wrap_width(),
            )
            preview.pack(fill="x", pady=(2, 0))
            self._track(preview, 120)

    def _on_create_collection(self) -> None:
        self._remember_collection_text()
        name = self._collection_name_var.get() if self._collection_name_var is not None else ""
        try:
            collection = self._collection_store().create(name, self._collection_text)
        except CollectionError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_status("collections", message, "error")
            return
        except Exception:
            log.exception("Collection could not be saved")
            self._set_status("collections", "The collection could not be saved.", "error")
            return
        self._collection_text = ""
        try:
            self.collection_box.delete("1.0", "end")
        except Exception:
            pass
        if self._collection_name_var is not None:
            self._collection_name_var.set("")
        self._refresh_collections(force=True)
        self._set_status(
            "collections",
            f"Saved “{collection.name}” with {len(collection.items)} link(s).",
            "ok",
        )

    def _on_restore_collection(self, collection_id: str) -> None:
        try:
            collection = self._collection_store().get(collection_id)
        except Exception:
            collection = None
        if collection is None:
            self._set_status("collections", "The collection no longer exists.", "error")
            return
        entries = [
            (item.url, item.manager_id, item.priority) for item in collection.items
        ]
        added = 0
        skipped = 0
        flagged = 0
        try:
            report = self._engine().add_collection_links(entries)
        except QueueError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_status("collections", f"No links were queued from “{collection.name}”. {message}", "error")
            return
        except Exception:
            log.exception("Collection could not be added to the queue")
            self._set_status(
                "collections",
                f"No links were queued from “{collection.name}”. The queue could not accept the collection.",
                "error",
            )
            return
        added = len(report.added)
        skipped = len(report.skipped)
        flagged = len(report.flagged)
        limited = max(0, len(collection.items) - added - skipped)
        if added:
            try:
                panel = self.app.queue_panel  # type: ignore[attr-defined]
                panel._row_signature = None
                panel.poll(force=True)
                panel._update_routing_hint()
            except Exception:
                log.debug("Queue panel refresh after collection restore failed", exc_info=True)
        message = f"Queued {added} of {len(collection.items)} link(s) from “{collection.name}”."
        if skipped:
            message += f" {skipped} duplicate(s) skipped."
        if limited:
            message += f" {limited} link(s) were not added because the queue is full."
        if flagged:
            message += f" {flagged} possible previously downloaded file(s) noted."
        tone = "ok" if added else ("warning" if skipped else "error")
        self._set_status("collections", message, tone)

    def _on_export_collection(self, collection_id: str) -> None:
        try:
            store = self._collection_store()
            collection = store.get(collection_id)
        except Exception:
            collection = None
        if collection is None:
            self._set_status("collections", "The collection no longer exists.", "error")
            return
        try:
            chosen = filedialog.asksaveasfilename(
                parent=self.winfo_toplevel(),
                title="Export collection",
                defaultextension=".json",
                initialfile=_safe_export_name(collection.name),
                filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            )
        except Exception:
            chosen = ""
        if not chosen:
            return
        try:
            target = store.export_file(chosen, collection_id)
        except CollectionError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_status("collections", message, "error")
            return
        except Exception:
            log.exception("Collection export failed")
            self._set_status("collections", "The collection could not be exported.", "error")
            return
        self._set_status(
            "collections",
            f"Exported “{collection.name}” to {Path(target).name}.",
            "ok",
        )

    def _on_import_collections(self) -> None:
        try:
            chosen = filedialog.askopenfilename(
                parent=self.winfo_toplevel(),
                title="Import collections",
                filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            )
        except Exception:
            chosen = ""
        if not chosen:
            return
        try:
            imported = self._collection_store().import_file(chosen)
        except CollectionError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_status("collections", message, "error")
            return
        except Exception:
            log.exception("Collection import failed")
            self._set_status("collections", "The collection file could not be imported.", "error")
            return
        self._refresh_collections(force=True)
        names = ", ".join(f"“{collection.name}”" for collection in imported[:3])
        if len(imported) > 3:
            names += f" and {len(imported) - 3} more"
        self._set_status(
            "collections",
            f"Imported {len(imported)} collection(s): {names}.",
            "ok",
        )

    def _on_delete_collection(self, collection_id: str) -> None:
        try:
            collection = self._collection_store().get(collection_id)
        except Exception:
            collection = None
        if collection is None:
            self._refresh_collections(force=True)
            return
        try:
            confirmed = bool(
                messagebox.askyesno(
                    "Delete collection",
                    f"Delete “{collection.name}”? This cannot be undone.",
                    parent=self.winfo_toplevel(),
                )
            )
        except Exception:
            confirmed = False
        if not confirmed:
            return
        try:
            deleted = self._collection_store().delete(collection_id)
        except CollectionError as exc:
            self._set_status("collections", exc.message, "error")
            return
        self._refresh_collections(force=True)
        if deleted:
            self._set_status("collections", f"Deleted “{collection.name}”.", "ok")
