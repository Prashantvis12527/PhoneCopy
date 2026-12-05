#!/usr/bin/env python3
"""Phone Copy: copy files between this Mac and an Android phone over USB (adb).

Run:  python3 phone_copy.py

  1. Pick where to look first: This Mac or Phone (one list, never side by side).
  2. Click any file to see an automatic preview. Videos play right inside the app.
  3. Select files and press "Copy to…" to choose the destination (Mac or Phone, any folder),
     or press Copy, go anywhere, and press Paste here.

Every transfer is saved in History. Double-click a row to jump to the file.

Files:  core.py (adb, sides, copying)  ·  ui_kit.py (theme, icons, widgets)  ·  phone_copy.py (this app)
"""
import datetime as dt
import hashlib
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import messagebox, ttk

import core
import macdnd
import ui_kit as kit
from core import (CAN_PLAY_VIDEO, CATEGORIES, FFMPEG, FFPLAY, KNOWN_BINARY, MacSide, PhoneSide, TEXT_EXTS,
                  VIDEO_EXTS, adb, category_of, copy_items, detect_phone, fmt_clock, fmt_size, icon_for,
                  kind_of, load_json, make_thumbnail, parent_of, probe_video, save_json, sniff_text)
from ui_kit import C, F, HAVE_PIL

if HAVE_PIL:
    from PIL import Image, ImageTk

POLL_MS = 3000
PREVIEW_WIDTH = 420
AUDIO_LAG = core.AUDIO_LAG
# Tk has to copy every frame to the screen, so a frame may only have so many pixels to stay at 30 fps
PIXEL_BUDGET = 360_000 if HAVE_PIL else 230_000
FULL_RATE_PIXELS = 250_000   # frames up to this size play at 30 fps, bigger ones at 20 fps


SHOW_KINDS = {                      # "Show" filter: label and the file kinds it keeps (folders always stay)
    "all": ("All items", None),
    "image": ("Photos", {"image"}),
    "video": ("Videos", {"video"}),
    "audio": ("Music and audio", {"audio"}),
    "doc": ("Documents", {"doc", "sheet", "slides"}),
    "archive": ("Archives and apps", {"archive", "app"}),
}


def file_kind(name, is_dir):
    """Key into the file-icon palette: folder, image, video, audio, doc, sheet, slides, archive, app, file."""
    if is_dir:
        return "folder"
    ext = os.path.splitext(name)[1].lower()
    for key, (_label, _emoji, exts) in CATEGORIES.items():
        if ext in exts:
            return key
    return "file"


KIND_GLYPH = {"folder": "folder", "image": "image", "video": "film", "audio": "music", "doc": "doc",
              "sheet": "doc", "slides": "doc", "archive": "doc", "app": "doc", "file": "doc"}


def friendly_error(exc):
    """A short title and an explanation for the most common folder errors."""
    text = str(exc)
    if "not permitted" in text or "Permission denied" in text:
        return ("Access was blocked",
                "Phone Copy isn't allowed to open this folder. On a Mac, allow it in System Settings › "
                "Privacy & Security › Files and Folders.")
    if "No such file" in text or "not found" in text:
        return "Folder not found", "It may have been moved or deleted."
    return "Can't open this folder", text


def short_path(path, keep=2):
    """The last `keep` folders of a path, with an ellipsis when it was shortened."""
    parts = [p for p in path.split("/") if p]
    return path if len(parts) <= keep else "…/" + "/".join(parts[-keep:])


def frame(parent, bg=None, **kw):
    return tk.Frame(parent, bg=bg or C["surface"], bd=0, highlightthickness=0, **kw)


def label(parent, text="", font="body", fg="text", bg=None, **kw):
    return tk.Label(parent, text=text, font=F[font], fg=C[fg], bg=bg or kit._bg(parent), **kw)


def card(parent):
    """A white panel with a 1px border. Returns (outer, inner)."""
    outer = tk.Frame(parent, bg=C["border"], padx=1, pady=1)
    inner = tk.Frame(outer, bg=C["surface"])
    inner.pack(fill="both", expand=True)
    return outer, inner


# ---------------------------------------------------------------------------------------------
# One browsable location (Mac or Phone, switchable)
# ---------------------------------------------------------------------------------------------

class Browser:
    """A single file list with a This Mac / Phone switch, Places, search and sorting.

    The main window has one of these. The destination picker has another one
    (folders only), so you always choose the source and the destination separately.
    """

    def __init__(self, app, parent, key="mac", prefix="", folders_only=False, allow_search=True,
                 on_select=None, on_change=None):
        self.app = app
        self.prefix = prefix
        self.folders_only = folders_only
        self.allow_search = allow_search
        self.on_select, self.on_change = on_select, on_change
        self.key = key
        self.state = {k: {"path": app.settings.get(f"{prefix}{k}_path", ""), "back": []}
                      for k in ("mac", "phone")}
        self.entries, self.rows = [], {}
        self.mode = "folder"          # "folder" or "search"
        self.token = 0
        self.place_items = []
        self._hover_row = None
        self._loading = False
        self._load_job = None
        self.hidden = tk.BooleanVar(value=False)
        # view options: only the main browser remembers them (the destination picker is always a list)
        self.remember = not folders_only and not prefix
        st = app.settings if self.remember else {}
        self.view = tk.StringVar(value=st.get("view", "list") if not folders_only else "list")
        self.tile = tk.StringVar(value=st.get("tile", "m"))
        self.show_kind = tk.StringVar(value=st.get("show_kind", "all"))
        self.folders_first = tk.BooleanVar(value=st.get("folders_first", True))
        self.sort_var = tk.StringVar(value=st.get("sort", "name"))
        self.sort_key = self.sort_var.get() if self.sort_var.get() in ("name", "size", "modified", "kind") else "name"
        self.sort_rev = bool(st.get("sort_rev", False))
        self.desc = tk.BooleanVar(value=self.sort_rev)
        app.browsers.append(self)
        self.grid = None
        self._build(parent)

    # ----- convenience -----

    @property
    def side(self):
        return self.app.sides[self.key]

    @property
    def path(self):
        return self.state[self.key]["path"]

    # ----- layout -----

    def _build(self, parent):
        self.outer, cardf = card(parent)

        head = frame(cardf)
        head.pack(fill="x", padx=18, pady=(16, 12))
        self.seg = kit.Segmented(head, [("mac", "This Mac", "monitor"), ("phone", "Phone", "phone")],
                                 self._seg_clicked, value=self.key, bg=C["surface"])
        self.seg.pack(side="left")
        usage = frame(head)
        usage.pack(side="right")
        self.space = label(usage, "", "caption", "muted")
        self.space.pack(side="top", anchor="e")
        self.usage = kit.UsageBar(usage, width=150, bg=C["surface"])
        self.usage.pack(side="top", anchor="e", pady=(4, 0))

        nav = frame(cardf)
        nav.pack(fill="x", padx=18, pady=(0, 10))
        self.btn_back = kit.Btn(nav, glyph="chev_l", kind="ghost", command=self.go_back, tip="Back  ⌘[",
                                bg=C["surface"])
        self.btn_back.pack(side="left")
        self.btn_up = kit.Btn(nav, glyph="arrow_up", kind="ghost", command=self.go_up,
                              tip="Enclosing folder  ⌘↑", bg=C["surface"])
        self.btn_up.pack(side="left", padx=(2, 8))
        self.btn_refresh = kit.Btn(nav, glyph="refresh", kind="ghost", command=self.refresh,
                                   tip="Refresh  ⌘R", bg=C["surface"])
        self.btn_refresh.pack(side="right", padx=(8, 0))
        self.pathbar = kit.PathBar(nav, self.navigate)
        self.pathbar.pack(side="left", fill="x", expand=True)

        if self.allow_search:
            bar = frame(cardf)
            bar.pack(fill="x", padx=18, pady=(0, 14))
            self.search = kit.Field(bar, placeholder="Filter this folder  ·  Enter searches subfolders",
                                    glyph="search", clearable=True, on_change=self._filter_changed,
                                    on_submit=self.deep_search, on_escape=self.clear_search)
            self.search.pack(side="left", fill="x", expand=True)
            kit.Btn(bar, text="Search subfolders", kind="ghost", size="sm", command=self.deep_search,
                    bg=C["surface"]).pack(side="left", padx=(8, 4))
            kit.Switch(bar, "Hidden files", self.hidden, command=self.refresh, bg=C["surface"]).pack(side="left")
            if not self.folders_only:
                tk.Frame(bar, bg=C["border2"], width=1, height=22).pack(side="left", padx=(14, 10))
                self.view_switch = kit.IconSwitch(bar, [("list", "list", "View as list  ⌃⌘1"),
                                                        ("grid", "grid", "View as grid  ⌃⌘2")],
                                                  self.set_view, value=self.view.get(), bg=C["surface"])
                self.view_switch.pack(side="left")
                self.btn_view = kit.Btn(bar, glyph="sliders", kind="ghost", command=self.view_menu,
                                        tip="View options: sort, show, icon size", bg=C["surface"])
                self.btn_view.pack(side="left", padx=(6, 0))
        else:
            self.search = None
            frame(cardf).pack(pady=3)

        tk.Frame(cardf, bg=C["border"], height=1).pack(fill="x")
        body = frame(cardf)
        body.pack(fill="both", expand=True)

        side = frame(body, bg=C["surface2"], width=200)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        label(side, "PLACES", "caption_b", "muted", bg=C["surface2"]).pack(anchor="w", padx=18, pady=(14, 6))
        self.places_frame = kit.ScrollFrame(side, bg=C["surface2"])
        self.places_frame.pack(fill="both", expand=True, padx=(8, 0), pady=(0, 8))
        tk.Frame(body, bg=C["border"], width=1).pack(side="left", fill="y")

        lst = frame(body)
        lst.pack(side="left", fill="both", expand=True)
        self.tree = ttk.Treeview(lst, columns=("size", "modified"), selectmode="browse" if self.folders_only
                                 else "extended")
        self.tree.column("#0", width=320, stretch=True)
        self.tree.column("size", width=96, anchor="e", stretch=False)
        self.tree.column("modified", width=170, stretch=False)
        if self.folders_only:
            self.tree.configure(displaycolumns=("modified",))
        self.tree.tag_configure("hover", background=C["hover"])
        self.tree.tag_configure("drop", background=C["accent_soft"])
        self._headings()
        self.scroll = kit.Scrollbar(lst, command=self.tree.yview, bg=C["surface"])
        self.tree.configure(yscrollcommand=self.scroll.set)
        self.scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        if not self.folders_only:
            self.grid = GridView(self, lst)
            self.grid.size = self.tile.get() if self.tile.get() in GridView.TILE else "m"
        # Widgets that are mapped for the first time flash black for a moment on macOS, so the empty-folder
        # message lives in a holder that stays in place under the list and is only raised when needed.
        self.empty_holder = tk.Frame(lst, bg=C["surface"])
        self.empty = kit.EmptyState(self.empty_holder, bg=C["surface"])
        self.empty.place(relx=0.5, rely=0.42, anchor="center")
        self.empty_holder.place(x=0, y=0, relwidth=1, relheight=1)
        self.empty_holder.lower()
        self.empty_visible = False
        self.loading = kit.LoadingOverlay(lst, on_cancel=self.cancel_loading, bg=C["surface"])  # sits under the list

        tk.Frame(cardf, bg=C["border"], height=1).pack(fill="x")
        foot = frame(cardf, bg=C["surface"])
        foot.pack(fill="x", padx=18, pady=(8, 9))
        self.info = label(foot, "", "caption", "muted")
        self.info.pack(side="left")
        self.mode_label = label(foot, "", "caption", "muted")
        self.mode_label.pack(side="right")

        t = self.tree
        t.bind("<Double-1>", lambda _e: self.open_selected())
        t.bind("<Return>", lambda _e: self.open_selected())
        t.bind("<<TreeviewSelect>>", lambda _e: self._selection_changed())
        t.bind("<Motion>", self._on_motion)
        t.bind("<Leave>", lambda _e: self._set_hover(None))
        if not self.folders_only:
            for seq in ("<Button-2>", "<Button-3>", "<Control-Button-1>"):
                t.bind(seq, self._context)
            t.bind("<ButtonPress-1>", self._press, add="+")
            t.bind("<B1-Motion>", self._drag_motion, add="+")
            t.bind("<ButtonRelease-1>", self._release, add="+")
        self._press_info = None

    # ----- dragging rows out to Finder -----

    def _press(self, event):
        row = self.tree.identify_row(event.y)
        self._press_info = {"x": event.x, "y": event.y, "row": row, "dragged": False, "keep": False}
        # pressing a row that is already part of a multi-selection must not collapse the selection,
        # otherwise several files could never be dragged together
        shift_or_cmd = event.state & 0x0001 or event.state & 0x0008 or event.state & 0x0004 or event.state & 0x0010
        if row and row in self.tree.selection() and len(self.tree.selection()) > 1 and not shift_or_cmd:
            self._press_info["keep"] = True
            self.tree.focus_set()
            return "break"

    def _drag_motion(self, event):
        info = self._press_info
        if not info or info["dragged"] or self.key != "phone" or not self.side.ready():
            return
        if abs(event.x - info["x"]) + abs(event.y - info["y"]) < 10:
            return
        if info["row"] not in self.tree.selection():
            return
        entries = self.selected()
        if entries:
            info["dragged"] = True
            self.app.begin_drag_out(entries)
            return "break"

    def _release(self, event):
        info, self._press_info = self._press_info, None
        if info and info["keep"] and not info["dragged"] and info["row"]:
            self.tree.selection_set(info["row"])          # a plain click on one of several selected rows

    def close(self):
        self.token += 1  # late results from background work are now ignored
        if self in self.app.browsers:
            self.app.browsers.remove(self)

    # ----- search -----

    def term(self):
        return self.search.text if self.search is not None else ""

    def _filter_changed(self):
        if self.mode == "search":
            return
        self.render()

    def _reset_search(self):
        if self.search is not None:
            self.search.set_text("", notify=False)

    # ----- headings / sorting -----

    def _headings(self):
        labels = {"name": "Name", "size": "Size", "modified": "Modified"}
        cols = {"name": "#0", "size": "size", "modified": "modified"}
        for key, col in cols.items():
            text = labels[key] + ((" ▼" if self.sort_rev else " ▲") if key == self.sort_key else "")
            self.tree.heading(col, text=text, anchor="e" if key == "size" else "w",
                              command=lambda k=key: self.sort_by(k))

    def sort_by(self, key):
        self.set_sort(key, not self.sort_rev if self.sort_key == key else key not in ("name", "kind"))

    # ----- hover highlight -----

    def _on_motion(self, e):
        row = self.tree.identify_row(e.y)
        if row != self._hover_row:
            self._set_hover(row or None)

    def _set_hover(self, row):
        old = self._hover_row
        self._hover_row = row
        for r, on in ((old, False), (row, True)):
            if r and self.tree.exists(r):
                tags = [t for t in self.tree.item(r, "tags") if t != "hover"]
                if on and r not in self.tree.selection():
                    tags.append("hover")
                self.tree.item(r, tags=tags)

    # ----- places -----

    def set_places(self, places):
        for item in self.place_items:
            item[1].destroy()
        self.place_items = []
        for name, path, glyph in places:
            it = kit.SideItem(self.places_frame.inner, name, glyph, lambda p=path: self.navigate(p),
                              bg=C["surface2"])
            it.pack(fill="x", pady=1, padx=(0, 8))
            self.place_items.append((path, it))
        self._highlight_place()

    def refresh_places(self, key):
        if key == self.key:
            self.set_places(self.app.places.get(key, []))

    def _highlight_place(self):
        for path, it in self.place_items:
            it.set_selected(path == self.path)

    def _seg_clicked(self, key):
        self.set_side(key)

    def _show_empty(self):
        self.empty_visible = True
        self.empty_holder.lift()

    def _hide_empty(self):
        self.empty_visible = False
        self.empty_holder.lower()

    # ----- loading feedback -----

    def _start_loading(self, title, message):
        """Cover the list with a spinner, unless the folder opens so fast that it would only flicker."""
        self._stop_loading()
        self._loading = True
        self._load_job = self.app.root.after(120, lambda: self._show_loading(title, message))
        self._tell_app()

    def _show_loading(self, title, message):
        self._load_job = None
        if self._loading:
            self._hide_empty()
            self.loading.show(title, message)
            self.info.configure(text="Loading…")

    def _stop_loading(self):
        was = self._loading
        self._loading = False
        if self._load_job:
            self.app.root.after_cancel(self._load_job)
            self._load_job = None
        self.loading.hide()
        if was:
            self._tell_app()

    def _tell_app(self):
        """Refresh the toolbar and preview: the selection counts as empty while loading."""
        if self.on_select:
            self.on_select(self)

    def cancel_loading(self):
        """Stop waiting for a folder and put the screen back as it was."""
        self.token += 1                      # whatever the slow folder returns later is ignored
        self._stop_loading()
        st = self.state[self.key]
        if st["path"]:
            self.pathbar.set(self.side.crumbs(st["path"]), st["path"])
            self._highlight_place()
        self._update_info()
        self.mode_label.configure(text="")
        self.app.set_status("Cancelled.")

    # ----- switching and loading -----

    def show_message(self, glyph, title, message="", action=None, tint=None):
        self.token += 1
        self._stop_loading()
        self.entries, self.rows = [], {}
        self._hover_row = None
        self.tree.delete(*self.tree.get_children())
        self.empty.set(glyph, title, message, action, tint)
        self._show_empty()
        self.info.configure(text="")
        self.mode_label.configure(text="")
        self.space.configure(text="")
        self.usage.clear()
        self.pathbar.set([], "")
        self.btn_back.configure(state="disabled")
        self.btn_up.configure(state="disabled")
        self._changed()
        self._selection_changed()

    def show_phone_message(self):
        glyph, title, message, action, tint = self.app.phone_empty
        self.show_message(glyph, title, message, action, tint)

    def set_side(self, key, path=None, select=None):
        """Switch between This Mac and Phone (optionally jumping to a folder)."""
        self.token += 1
        self._stop_loading()
        self.key = key
        self.seg.set(key)
        self._reset_search()
        self.mode = "folder"
        self.set_places(self.app.places.get(key, []))
        if not self.side.ready():
            return self.show_phone_message()
        target = path or self.state[key]["path"] or self.side.default_path()
        self.navigate(target, push=path is not None, select=select, fallback=self.side.default_path())

    def phone_changed(self):
        if self.key == "phone":
            self.set_side("phone")

    def navigate(self, path, push=True, select=None, fallback=None):
        if not self.side.ready():
            return self.app.set_status("Connect and unlock the phone first.", error=True)
        path = (path or self.side.default_path()).rstrip("/") or "/"
        self.token += 1
        token, key, hidden = self.token, self.key, self.hidden.get()
        side = self.side
        self.app.set_status(f"Opening {path}…")
        # Shift the screen to the clicked folder right away: the path bar and Places move now, and a
        # spinner covers the old list, so a big folder never looks like a frozen app.
        crumbs = side.crumbs(path)
        self.pathbar.set(crumbs, path)
        for p, it in self.place_items:
            it.set_selected(p == path)
        self._start_loading(f"Opening “{crumbs[-1][0]}”", f"Reading the folder from {side.title}…")

        def done(entries, error):
            if token != self.token:
                return
            self._stop_loading()
            if error:
                if fallback and fallback != path:
                    return self.navigate(fallback, push=False)
                self.app.set_status(f"Can't open {path}: {error}", error=True)
                if not self.entries:   # nothing is on screen yet, so explain instead of showing an empty folder
                    title, why = friendly_error(error)
                    home = (str(Path.home()), "Open your Home folder") if key == "mac" else ("/sdcard", "Open Internal storage")
                    return self.show_message("alert", title, why, (home[1], lambda: self.navigate(home[0])), C["warning"])
                if self.path:
                    self.pathbar.set(side.crumbs(self.path), self.path)
                    self._highlight_place()
                self._update_info()
                return
            st = self.state[key]
            if push and st["path"] and path != st["path"]:
                st["back"] = (st["back"] + [st["path"]])[-50:]
            st["path"], self.mode, self.entries = path, "folder", entries
            self._hide_empty()
            self.pathbar.set(side.crumbs(path), path)
            self._reset_search()
            self.mode_label.configure(text="")
            self.render(select=select)
            self._highlight_place()
            self.btn_back.configure(state="normal" if st["back"] else "disabled")
            self.btn_up.configure(state="normal" if path != "/" else "disabled")
            self.app.set_status(f"{side.title}: {path}")
            self.app.settings[f"{self.prefix}{key}_path"] = path
            save_json(core.SETTINGS_FILE, self.app.settings)
            self._load_space(path, token)
            self._changed()
        self.app.run_bg(lambda: side.list(path, hidden), done)

    def _load_space(self, path, token):
        side = self.side

        def done(result, error):
            if token == self.token and not error and result:
                free, total = result
                self.space.configure(text=f"{fmt_size(free)} free of {fmt_size(total)}")
                self.usage.set(1 - free / total if total else 0)
        self.app.run_bg(lambda: side.free_space(path), done)

    def refresh(self, select=None):
        if self.mode == "search" and self.term():
            self.deep_search()
        elif self.path:
            self.navigate(self.path, push=False, select=select)

    def go_back(self):
        back = self.state[self.key]["back"]
        if back:
            self.navigate(back.pop(), push=False)

    def go_up(self):
        if self.path:
            self.navigate(parent_of(self.path))

    def deep_search(self):
        term = self.term()
        if not term:
            if self.search is not None:
                self.search.focus()
            return self.app.set_status("Type a name to search for.", error=True)
        if not self.side.ready() or not self.path:
            return
        self.token += 1
        token, root, hidden, side = self.token, self.path, self.hidden.get(), self.side
        self.app.set_status(f"Searching for “{term}” in {root}…")
        self.mode_label.configure(text="Searching…")
        self._start_loading(f"Searching for “{term}”", f"Looking through {short_path(root)} and its subfolders…")

        def done(result, error):
            if token != self.token:
                return
            self._stop_loading()
            if error:
                self.mode_label.configure(text="")
                return self.app.set_status(f"Search failed: {error}", error=True)
            results, truncated = result
            self.mode, self.entries = "search", results
            self.render()
            more = f" (first {len(results)})" if truncated else ""
            self.mode_label.configure(text=f"Search results{more} · Esc to go back")
            self.app.set_status(f"Found {len(results)}{'+' if truncated else ''} matches for “{term}” in {root}")
        self.app.run_bg(lambda: side.search(root, term, hidden), done)

    def clear_search(self):
        was_search = self.mode == "search"
        self._reset_search()
        if was_search:
            self.navigate(self.path, push=False)
        else:
            self.render()

    # ----- rendering -----

    def render(self, select=None, keep_selection=False):
        if keep_selection:
            select = [self.rows[i]["path"] for i in self.tree.selection() if i in self.rows]
            by = "path"
        else:
            by = "name"
        term = self.term().lower()
        pool = [e for e in self.entries if e["is_dir"]] if self.folders_only else self.entries
        shown = [e for e in pool if not term or term in (e["rel"] or e["name"]).lower()]
        wanted_kinds = SHOW_KINDS.get(self.show_kind.get(), (None, None))[1]
        if wanted_kinds and not self.folders_only:
            shown = [e for e in shown if e["is_dir"] or file_kind(e["name"], False) in wanted_kinds]
        keys = {
            "name": lambda e: (e["rel"] or e["name"]).lower(),
            "size": lambda e: e["size"] if e["size"] is not None else -1,
            "modified": lambda e: e["mtime"],
            "kind": lambda e: (kind_of(e["name"], e["is_dir"]).lower(), (e["rel"] or e["name"]).lower()),
        }
        shown.sort(key=keys[self.sort_key], reverse=self.sort_rev)
        if self.folders_first.get() or self.folders_only:
            shown.sort(key=lambda e: not e["is_dir"])

        self._hover_row = None
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        wanted = set(select or [])
        picked = []
        for e in shown:
            name = e["rel"] if self.mode == "search" and e["rel"] else e["name"]
            kind = file_kind(e["name"], e["is_dir"])
            icon = kit.file_icon(kind, 22)
            if icon is not None:
                iid = self.tree.insert("", "end", text="  " + name, image=icon,
                                       values=(fmt_size(e["size"]), e["modified"]))
            else:
                iid = self.tree.insert("", "end", text=f" {icon_for(e['name'], e['is_dir'])}  {name}",
                                       values=(fmt_size(e["size"]), e["modified"]))
            self.rows[iid] = e
            if e[by] in wanted:
                picked.append(iid)
        if self.grid is not None and self.view_is_grid():
            self.grid.render()
        self._stack()
        if picked:
            self.tree.selection_set(picked)
            self.tree.see(picked[0])
            self.tree.focus(picked[0])
            if self.grid is not None and self.view_is_grid():
                self.grid.see(picked[0])

        if shown:
            self._hide_empty()
        else:
            if not pool:
                if self.mode == "search":
                    self.empty.set("search", "No matches", "Nothing in this folder or its subfolders matches.")
                elif self.folders_only:
                    self.empty.set("folder", "No folders here", "You can still copy into this folder.")
                else:
                    self.empty.set("folder", "This folder is empty", "Copy files here or drop something into it.")
            else:
                self.empty.set("search", "No results", f"Nothing here matches “{self.term()}”.")
            self._show_empty()
        self._update_info(len(pool))
        self._selection_changed()

    def _update_info(self, total=None):
        if total is None:
            total = len([e for e in self.entries if e["is_dir"]]) if self.folders_only else len(self.entries)
        shown = len(self.rows)
        noun = "folder" if self.folders_only else "item"
        text = f"{shown} {noun}{'s' if shown != 1 else ''}" if shown == total else f"{shown} of {total} {noun}s"
        sel = self.selected()
        if sel and not self.folders_only:
            size = sum(e["size"] or 0 for e in sel)
            text += f"  ·  {len(sel)} selected" + (f" ({fmt_size(size)})" if size else "")
        self.info.configure(text=text)

    def selected(self):
        if self._loading:      # the list is covered by the spinner, so it must not be acted on
            return []
        return [self.rows[i] for i in self.tree.selection() if i in self.rows]

    def _selection_changed(self):
        for r in self.tree.selection():   # a selected row never keeps the hover tint
            tags = [t for t in self.tree.item(r, "tags") if t != "hover"]
            self.tree.item(r, tags=tags)
        if self.grid is not None and self.view_is_grid():
            self.grid.sync_selection()
        self._update_info()
        if self.on_select:
            self.on_select(self)

    def _changed(self):
        if self.on_change:
            self.on_change(self)

    # ----- view options -----

    def view_is_grid(self):
        return self.grid is not None and self.view.get() == "grid"

    def _stack(self):
        """Put the list or the grid in front; the empty message and the spinner stay above both."""
        if self.grid is None:
            return
        if self.view_is_grid():
            self.grid.frame.lift()
        else:
            self.grid.frame.lower()
        if self.empty_visible:
            self.empty_holder.lift()
        if self.loading.winfo_ismapped() and self._loading:
            self.loading.lift()

    def _save_view(self):
        if self.remember:
            self.app.settings.update(view=self.view.get(), tile=self.tile.get(), show_kind=self.show_kind.get(),
                                     folders_first=self.folders_first.get(), sort=self.sort_key,
                                     sort_rev=self.sort_rev)
            save_json(core.SETTINGS_FILE, self.app.settings)

    def set_view(self, view):
        if self.grid is None or view not in ("list", "grid"):
            return
        self.view.set(view)
        self.view_switch.set(view)
        self._save_view()
        if view == "grid":
            self.grid.render()
            sel = self.tree.selection()
            if sel:
                self.grid.see(sel[0])
            self.grid.canvas.focus_set()
        else:
            self.tree.focus_set()
            sel = self.tree.selection()
            if sel:
                self.tree.see(sel[0])
        self._stack()

    def set_tile(self, size):
        if self.grid is None:
            return
        order = list(GridView.TILE)
        if size in ("+", "-"):
            i = order.index(self.tile.get()) + (1 if size == "+" else -1)
            size = order[min(max(i, 0), len(order) - 1)]
        self.tile.set(size)
        self.grid.size = size
        self._save_view()
        if self.view.get() != "grid":
            self.set_view("grid")
        else:
            self.grid.layout()

    def set_sort(self, key=None, descending=None):
        if key is not None:
            self.sort_key = key
            self.sort_var.set(key)
        if descending is not None:
            self.sort_rev = descending
            self.desc.set(descending)
        self._headings()
        self._save_view()
        self.render(keep_selection=True)

    def set_show(self, kind):
        self.show_kind.set(kind)
        self._save_view()
        self.render(keep_selection=True)

    def view_menu(self):
        m = self.app.build_view_menu(tk.Menu(self.app.root, tearoff=0), self)
        b = self.btn_view
        try:
            m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 4)
        finally:
            m.grab_release()

    # ----- actions -----

    def open_selected(self):
        sel = self.selected()
        if len(sel) != 1:
            return
        e = sel[0]
        if e["is_dir"]:
            self.navigate(e["path"])
        elif self.mode == "search":
            self.show_in_folder(e)
        elif not self.folders_only:
            self.app.open_file(self.key, e)

    def show_in_folder(self, e):
        self.navigate(parent_of(e["path"]), select=[e["name"]])

    def _context(self, e):
        row = self.tree.identify_row(e.y)
        if row and row not in self.tree.selection():
            self.tree.selection_set(row)
        self.app.context_menu(self, e.x_root, e.y_root)
        return "break"


# ---------------------------------------------------------------------------------------------
# Thumbnails and the grid view
# ---------------------------------------------------------------------------------------------

THUMB_KINDS = {"image", "video"}
MAC_THUMB_KINDS = THUMB_KINDS | {"doc", "sheet", "slides"}
PAGE_EXTS = {".pdf", ".doc", ".docx", ".pages", ".rtf", ".xls", ".xlsx", ".numbers", ".ppt", ".pptx", ".key"}


class Thumbs:
    """Small pictures of photos and videos for the grid, made in the background two at a time.

    The newest request is served first, so the tiles on screen fill in before the ones scrolled
    past. Pictures are kept on disk (in the user's Caches folder) so a folder opens instantly the
    next time, and the last few hundred are also kept in memory."""

    MEMORY = 600

    def __init__(self, app):
        self.app = app
        self.dir = Path.home() / "Library" / "Caches" / "com.phonecopy.app" / "thumbs"
        self.dir.mkdir(parents=True, exist_ok=True)
        for d in (self.dir, self.dir.parent):            # pictures of your photos: for your eyes only
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass
        self.mem = {}                       # key -> PhotoImage
        self.failed = set()
        self.waiting = []                   # newest last
        self.queued = {}                    # key -> list of callbacks
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.workers = 0
        threading.Thread(target=self._prune, daemon=True).start()

    def _prune(self, days=30):
        cutoff = time.time() - days * 86400
        for f in self.dir.glob("*.png"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass

    @staticmethod
    def can(side_key, entry):
        kind = file_kind(entry["name"], entry["is_dir"])
        if kind not in (MAC_THUMB_KINDS if side_key == "mac" else THUMB_KINDS):
            return False
        if kind not in THUMB_KINDS and os.path.splitext(entry["name"])[1].lower() not in PAGE_EXTS:
            return False                    # plain text and code look better as their icon
        return bool(core.FFMPEG) or side_key == "mac"

    def key(self, side_key, entry, size):
        raw = f"{side_key}|{entry['path']}|{entry.get('size')}|{entry.get('mtime')}|{size}"
        return hashlib.sha1(raw.encode()).hexdigest()

    def get(self, side_key, entry, size, on_ready):
        """The picture if it is ready; otherwise None, and `on_ready(key)` is called once it is."""
        key = self.key(side_key, entry, size)
        if key in self.mem:
            return self.mem[key]
        if key in self.failed:
            return None
        png = self.dir / f"{key}.png"
        if png.exists():
            photo = self._load(key, png, size)
            if photo is not None:
                return photo
        with self.lock:
            if key in self.queued:
                self.queued[key].append(on_ready)
                self.waiting = [w for w in self.waiting if w[0] != key] + [w for w in self.waiting if w[0] == key]
                return None
            if side_key == "phone":
                if not self.app.sides["phone"].ready():
                    return None
                source, local = self.app.stream_url(entry), False
            else:
                source, local = entry["path"], True
            self.queued[key] = [on_ready]
            self.waiting.append((key, source, file_kind(entry["name"], False), str(png), size, local))
            if self.workers < 2:
                self.workers += 1
                threading.Thread(target=self._work, daemon=True).start()
        return None

    def forget_waiting(self):
        """Drop requests that have not started (for example after leaving the folder)."""
        with self.lock:
            for key, *_rest in self.waiting:
                self.queued.pop(key, None)
            self.waiting = []

    def _work(self):
        while True:
            with self.lock:
                if not self.waiting:
                    self.workers -= 1
                    return
                key, source, kind, out, size, local = self.waiting.pop()
            try:
                made = core.grid_thumbnail(source, kind, out, size * 2, local=local)
            except Exception:
                made = None
            self.app.call_soon(lambda k=key, m=made, s=size: self._done(k, m, s))

    def _done(self, key, made, size):
        with self.lock:
            callbacks = self.queued.pop(key, [])
        if not made or self._load(key, Path(made), size) is None:
            self.failed.add(key)
            return
        for cb in callbacks:
            try:
                cb(key)
            except tk.TclError:
                pass

    def _load(self, key, png, size):
        if not kit.HAVE_PIL:
            return None
        try:
            from PIL import Image, ImageDraw, ImageOps, ImageTk
            img = Image.open(png)
            if img.mode in ("RGBA", "LA", "P"):        # pages with transparency go on white, not black
                img = img.convert("RGBA")
                white = Image.new("RGBA", img.size, (255, 255, 255, 255))
                img = Image.alpha_composite(white, img)
            img = img.convert("RGB")
            img = ImageOps.fit(img, (size, size), Image.LANCZOS)
            mask = Image.new("L", (size * 4, size * 4), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, size * 4 - 1, size * 4 - 1], radius=size * 4 // 12, fill=255)
            img.putalpha(mask.resize((size, size), Image.LANCZOS))
            photo = ImageTk.PhotoImage(img)
        except Exception:
            self.failed.add(key)
            return None
        if len(self.mem) >= self.MEMORY:
            for old in list(self.mem)[: self.MEMORY // 4]:
                self.mem.pop(old, None)
        self.mem[key] = photo
        return photo


class GridView:
    """The folder as a grid of tiles with thumbnails.

    The (hidden) Treeview stays the one place that holds the rows and the selection, so copy, paste,
    rename, delete, the context menu and drag and drop work the same in both views. This class only
    draws the rows as tiles and turns clicks and keys into Treeview selections."""

    TILE = {"s": 72, "m": 112, "l": 168}
    GAP, PAD = 8, 18

    def __init__(self, browser, parent):
        self.b, self.app = browser, browser.app
        S = C["surface"]
        self.frame = tk.Frame(parent, bg=S)
        self.canvas = tk.Canvas(self.frame, bg=S, bd=0, highlightthickness=0, takefocus=1, yscrollincrement=6)
        self.scroll = kit.Scrollbar(self.frame, command=self.canvas.yview, bg=S)
        self.canvas.configure(yscrollcommand=self._scrolled)
        self.scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.frame.place(x=0, y=0, relwidth=1, relheight=1)
        self.frame.lower()
        self.size = "m"
        self.order, self.tiles, self.keys = [], {}, {}
        self.cols, self.height = 1, 0
        self.hover = self.drop = self.anchor = None
        self._press = None
        self._layout_job = self._fetch_job = None
        self._width = 0
        self._selected = set()
        c = self.canvas
        c.bind("<Configure>", self._configured)
        c.bind("<Button-1>", self._click)
        c.bind("<Double-1>", self._double)
        c.bind("<B1-Motion>", self._drag)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<Motion>", self._motion)
        c.bind("<Leave>", lambda _e: self._set_hover(None))
        c.bind("<MouseWheel>", self._wheel)
        for seq in ("<Button-2>", "<Button-3>", "<Control-Button-1>"):
            c.bind(seq, self._context)
        for key, step in (("Left", (0, -1)), ("Right", (0, 1)), ("Up", (-1, 0)), ("Down", (1, 0))):
            c.bind(f"<{key}>", lambda e, s=step: self._arrow(s, e))
        c.bind("<Return>", lambda _e: self.b.open_selected())

    # ----- geometry -----

    def metrics(self):
        t = self.TILE[self.size]
        return t, t + 22, t + 84          # thumbnail, tile width, tile height

    def _configured(self, e):
        if e.width != self._width:
            self._width = e.width
            if self._layout_job:
                self.canvas.after_cancel(self._layout_job)
            self._layout_job = self.canvas.after(60, self.layout)

    def _wheel(self, e):
        if self.height > self.canvas.winfo_height():
            self.canvas.yview_scroll(-int(e.delta), "units")
            self._schedule_fetch()
        return "break"

    def _scrolled(self, first, last):
        self.scroll.set(first, last)
        self._schedule_fetch()

    def at(self, x, y):
        """The row id of the tile at canvas-widget point (x, y), or None."""
        cx, cy = self.canvas.canvasx(x), self.canvas.canvasy(y)
        _t, tw, th = self.metrics()
        for iid, tile in self.tiles.items():
            if tile["x"] <= cx <= tile["x"] + tw and tile["y"] <= cy <= tile["y"] + th:
                return iid
        return None

    # ----- drawing -----

    def render(self):
        self.order = list(self.b.tree.get_children())
        self.app.thumbs.forget_waiting()
        self.canvas.yview_moveto(0)
        self.layout()

    def layout(self):
        self._layout_job = None
        c = self.canvas
        c.delete("all")
        self.tiles, self.keys = {}, {}
        width = max(c.winfo_width(), 200)
        t, tw, th = self.metrics()
        self.cols = cols = max(1, (width - 2 * self.PAD + self.GAP) // (tw + self.GAP))
        used = cols * tw + (cols - 1) * self.GAP
        x0 = max(self.PAD, (width - used) // 2)
        name_font, cap_font = F["small"], F["caption"]
        for i, iid in enumerate(self.order):
            e = self.b.rows.get(iid)
            if e is None:
                continue
            row, col = divmod(i, cols)
            x, y = x0 + col * (tw + self.GAP), self.PAD + row * (th + self.GAP)
            bg = kit.round_rect(c, x, y, x + tw, y + th, 12, fill=C["surface"], outline="")
            kind = file_kind(e["name"], e["is_dir"])
            cx, cy = x + tw / 2, y + 11 + t / 2
            img = c.create_image(cx, cy)
            name = e["rel"] if self.b.mode == "search" and e["rel"] else e["name"]
            c.create_text(cx, y + t + 20, text=self._fit(name, tw - 14, name_font), font=name_font,
                          fill=C["text"], width=tw - 14, justify="center", anchor="n")
            caption = "Folder" if e["is_dir"] else fmt_size(e["size"])
            c.create_text(cx, y + th - 9, text=caption, font=cap_font, fill=C["muted"], anchor="s")
            self.tiles[iid] = {"x": x, "y": y, "bg": bg, "img": img, "kind": kind, "badge": False}
            self._set_icon(iid)
        rows = (len(self.order) + cols - 1) // cols
        self.height = 2 * self.PAD + rows * (th + self.GAP)
        c.configure(scrollregion=(0, 0, width, self.height))
        self.sync_selection()
        self._schedule_fetch()

    @staticmethod
    def _fit(name, width, font):
        """Shorten a long name in the middle so it fits on two lines: "VID_20260617…4530.mp4"."""
        room = width * 1.85
        if font.measure(name) <= room:
            return name
        tail = name[-8:]
        lo, hi = 1, len(name) - 8
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font.measure(name[:mid] + "…" + tail) <= room:
                lo = mid
            else:
                hi = mid - 1
        return name[:lo] + "…" + tail

    def _set_icon(self, iid, photo=None):
        tile = self.tiles.get(iid)
        if tile is None:
            return
        t = self.metrics()[0]
        c = self.canvas
        if photo is None:
            photo = kit.file_icon(tile["kind"], int(t * 0.66))
        if photo is not None:
            c.itemconfigure(tile["img"], image=photo)
        else:                                   # no Pillow: a plain text symbol instead of the icon
            c.delete(tile["img"])
            t, tw, _th = self.metrics()
            tile["img"] = c.create_text(tile["x"] + tw / 2, tile["y"] + 11 + t / 2, font=("Apple Color Emoji", t // 3),
                                        text=icon_for(self.b.rows[iid]["name"], tile["kind"] == "folder"))
        return photo

    def _thumb_ready(self, key):
        iid = next((i for i, k in self.keys.items() if k == key), None)
        if iid is None or iid not in self.tiles:
            return
        e = self.b.rows.get(iid)
        if e is None:
            return
        t = self.metrics()[0]
        photo = self.app.thumbs.get(self.b.key, e, t, self._thumb_ready)
        if photo is not None:
            self._show_thumb(iid, photo)

    def _show_thumb(self, iid, photo):
        tile = self.tiles[iid]
        c = self.canvas
        c.itemconfigure(tile["img"], image=photo)
        if tile["kind"] == "video" and not tile["badge"]:
            t, tw, _th = self.metrics()
            bx, by = tile["x"] + tw / 2, tile["y"] + 11 + t / 2
            r = max(11, t // 7)
            c.create_oval(bx - r, by - r, bx + r, by + r, fill="#000000", outline="", stipple="gray50")
            kit.draw_glyph(c, "play", bx + 1, by, r * 1.3, "#FFFFFF")
            tile["badge"] = True

    def _schedule_fetch(self):
        if self._fetch_job is None:
            self._fetch_job = self.canvas.after(90, self._fetch_visible)

    def _fetch_visible(self):
        """Ask for thumbnails of the tiles on screen (and one screen below)."""
        self._fetch_job = None
        if not self.b.view_is_grid() or not self.tiles:
            return
        c = self.canvas
        top = c.canvasy(0)
        bottom = top + c.winfo_height() * 2
        t = self.metrics()[0]
        side = self.b.key
        for iid in self.order:
            tile = self.tiles.get(iid)
            if tile is None or tile["y"] > bottom:
                if tile is not None and tile["y"] > bottom:
                    break
                continue
            if tile["y"] + 300 < top or iid in self.keys:
                continue
            e = self.b.rows.get(iid)
            if e is None or not Thumbs.can(side, e):
                continue
            self.keys[iid] = self.app.thumbs.key(side, e, t)
            photo = self.app.thumbs.get(side, e, t, self._thumb_ready)
            if photo is not None:
                self._show_thumb(iid, photo)

    # ----- selection look -----

    def _fill(self, iid):
        if iid == self.drop:
            return C["accent_soft"]
        if iid in self._selected:
            return C["select"]
        if iid == self.hover:
            return C["hover"]
        return C["surface"]

    def sync_selection(self):
        self._selected = set(self.b.tree.selection())
        for iid, tile in self.tiles.items():
            self.canvas.itemconfigure(tile["bg"], fill=self._fill(iid))

    def _repaint(self, *iids):
        for iid in iids:
            tile = self.tiles.get(iid)
            if tile:
                self.canvas.itemconfigure(tile["bg"], fill=self._fill(iid))

    def _set_hover(self, iid):
        if iid != self.hover:
            old, self.hover = self.hover, iid
            self._repaint(old, iid)

    def mark_drop(self, iid):
        if iid != self.drop:
            old, self.drop = self.drop, iid
            self._repaint(old, iid)

    def see(self, iid):
        tile = self.tiles.get(iid)
        if tile is None or not self.height:
            return
        c = self.canvas
        top, h = c.canvasy(0), c.winfo_height()
        th = self.metrics()[2]
        if tile["y"] < top:
            c.yview_moveto(max(0, tile["y"] - self.PAD) / self.height)
        elif tile["y"] + th > top + h:
            c.yview_moveto(max(0, tile["y"] + th + self.PAD - h) / self.height)

    # ----- mouse and keys -----

    def _motion(self, e):
        self._set_hover(self.at(e.x, e.y))

    def _click(self, e):
        self.canvas.focus_set()
        tree = self.b.tree
        iid = self.at(e.x, e.y)
        shift = bool(e.state & 0x0001)
        cmd = bool(e.state & 0x0008 or e.state & 0x0010)
        self._press = {"x": e.x, "y": e.y, "iid": iid, "keep": False, "dragged": False}
        if iid is None:
            if not (shift or cmd):
                tree.selection_set(())
            return
        if shift and self.anchor in self.order and not self.b.folders_only:
            a, b = sorted((self.order.index(self.anchor), self.order.index(iid)))
            tree.selection_set(self.order[a:b + 1])
        elif cmd and not self.b.folders_only:
            (tree.selection_remove if iid in tree.selection() else tree.selection_add)(iid)
            self.anchor = iid
        elif iid in tree.selection() and len(tree.selection()) > 1:
            self._press["keep"] = True           # may be the start of dragging several items
        else:
            tree.selection_set(iid)
            self.anchor = iid
        tree.focus(iid)

    def _release(self, _e):
        info, self._press = self._press, None
        if info and info["keep"] and not info["dragged"] and info["iid"]:
            self.b.tree.selection_set(info["iid"])
            self.anchor = info["iid"]

    def _drag(self, e):
        info = self._press
        b = self.b
        if not info or info["dragged"] or b.folders_only or b.key != "phone" or not b.side.ready():
            return
        if abs(e.x - info["x"]) + abs(e.y - info["y"]) < 10 or info["iid"] not in b.tree.selection():
            return
        entries = b.selected()
        if entries:
            info["dragged"] = True
            self.app.begin_drag_out(entries)

    def _double(self, e):
        iid = self.at(e.x, e.y)
        if iid:
            self.b.tree.selection_set(iid)
            self.b.open_selected()

    def _context(self, e):
        if self.b.folders_only:
            return "break"
        iid = self.at(e.x, e.y)
        if iid and iid not in self.b.tree.selection():
            self.b.tree.selection_set(iid)
        self.app.context_menu(self.b, e.x_root, e.y_root)
        return "break"

    def _arrow(self, step, e):
        if not self.order:
            return "break"
        tree = self.b.tree
        current = tree.focus() if tree.focus() in self.order else (tree.selection() or [None])[0]
        if current not in self.order:
            nxt = 0
        else:
            i = self.order.index(current)
            nxt = i + step[0] * self.cols + step[1]
            nxt = min(max(nxt, 0), len(self.order) - 1)
        iid = self.order[nxt]
        if e.state & 0x0001 and self.anchor in self.order and not self.b.folders_only:
            a, b = sorted((self.order.index(self.anchor), nxt))
            tree.selection_set(self.order[a:b + 1])
        else:
            tree.selection_set(iid)
            self.anchor = iid
        tree.focus(iid)
        self.see(iid)
        return "break"


# ---------------------------------------------------------------------------------------------
# In-app video player
# ---------------------------------------------------------------------------------------------

class VideoPlayer:
    """Plays video inside the preview panel. ffmpeg decodes picture frames, ffplay plays the sound.

    The picture follows a wall clock that starts together with the audio, so frames that are
    late are skipped and sound and picture stay together. Seeking, pausing, volume and mute
    simply restart the two helper processes at the right position.
    """

    def __init__(self, app, stage, bar_parent, popout=True):
        self.app, self.stage = app, stage
        self.path, self.info = None, None
        self.duration, self.fps, self.src_fps, self.has_audio = 0.0, 30.0, 30.0, False
        self.loaded = self.playing = self.ended = self.muted = False
        self.gen = 0
        self.size = (320, 180)
        self.start_pos = self.pos0 = self.t0 = 0.0
        self.q, self.pending = queue.Queue(), None
        self.procv = self.proca = None
        self.want_still = False
        self.tick_job = self.resize_job = None
        self.last_ui = 0.0
        self.frames_shown = 0

        self.photo = tk.PhotoImage(width=2, height=2)
        self.label = tk.Label(stage, image=self.photo, bg=C["stage"], bd=0, highlightthickness=0,
                              cursor="pointinghand")
        self.label.bind("<Button-1>", lambda _e: self.toggle())
        stage.bind("<Configure>", self._stage_resized, add="+")

        bg = C["surface"]
        self.bar = tk.Frame(bar_parent, bg=bg)
        top = tk.Frame(self.bar, bg=bg)
        top.pack(fill="x")
        self.t_cur = tk.Label(top, text="0:00", font=F["caption"], fg=C["muted"], bg=bg, width=5, anchor="w")
        self.t_cur.pack(side="left")
        self.seek_bar = kit.Slider(top, from_=0, to=1, value=0, length=200, bg=bg,
                                   on_release=self._seek_release, command=self._seek_drag)
        self.seek_bar.pack(side="left", fill="x", expand=True)
        self.t_tot = tk.Label(top, text="0:00", font=F["caption"], fg=C["muted"], bg=bg, width=5, anchor="e")
        self.t_tot.pack(side="left")

        row = tk.Frame(self.bar, bg=bg)
        row.pack(fill="x", pady=(6, 0))
        self.btn = kit.Btn(row, glyph="play", kind="primary", command=self.toggle, tip="Play / pause", bg=bg)
        self.btn.pack(side="left")
        self.mute_btn = kit.Btn(row, glyph="volume", kind="ghost", command=self.toggle_mute, tip="Mute", bg=bg)
        self.mute_btn.pack(side="left", padx=(10, 0))
        self.vol = kit.Slider(row, from_=0, to=100, value=app.settings.get("volume", 80), length=90, bg=bg,
                              on_release=self._volume_changed)
        self.vol.pack(side="left")
        if popout:
            kit.Btn(row, glyph="expand", kind="ghost", command=self.open_window, tip="Open in a larger window",
                    bg=bg).pack(side="right")

    def open_window(self):
        """Move playback into a larger player window (still inside the app)."""
        if self.loaded:
            pos = self.position()
            self.pause()
            PlayerWindow(self.app, self.path, self.info, pos)

    # ----- loading and stopping -----

    def load(self, path, info):
        """Show a still frame of the video and get ready to play it."""
        self.stop()
        self.path, self.info = path, info
        self.duration = max(float(info["duration"]), 0.1)
        self.src_fps = float(info["fps"] or 30.0)
        self.fps = self.src_fps
        self.has_audio = bool(info["has_audio"]) and bool(FFPLAY)
        self.loaded, self.ended = True, False
        self.seek_bar.configure(to=self.duration)
        self.t_tot.configure(text=fmt_clock(self.duration))
        # Show a picture from near the start, but playing still begins at 0:00
        self._begin(0.0, play=False, decode_from=min(1.0, self.duration * 0.1))

    def stop(self):
        self.loaded = self.playing = self.want_still = False
        self._kill_all()
        for job in (self.tick_job, self.resize_job):
            if job:
                self.app.root.after_cancel(job)
        self.tick_job = self.resize_job = None

    # ----- helpers -----

    @staticmethod
    def _kill(proc):
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def _kill_all(self):
        self.gen += 1  # tells the reader thread to stop
        self._kill(self.procv)
        self._kill(self.proca)
        self.procv = self.proca = None

    def _stage_size(self):
        w = max(160, self.stage.winfo_width() - 4)
        h = max(80, self.stage.winfo_height() - 4)
        if w * h > PIXEL_BUDGET:
            scale = math.sqrt(PIXEL_BUDGET / (w * h))
            w, h = int(w * scale), int(h * scale)
        return w & ~1, h & ~1   # even numbers keep ffmpeg happy

    def shown_size(self):
        return self.photo.width(), self.photo.height()

    def _audio_wanted(self):
        return bool(self.has_audio and not self.muted and self.vol.get() >= 1)

    def position(self):
        if not self.playing:
            return self.pos0
        return min(self.duration, self.pos0 + max(0.0, time.monotonic() - self.t0))

    # ----- starting the helper processes -----

    def _begin(self, pos, play, decode_from=None):
        """(Re)start picture and sound at `pos`. `decode_from` only changes which frame is decoded."""
        self._kill_all()
        limit = self.duration - 0.1
        self.pos0 = max(0.0, min(pos, limit))
        self.start_pos = max(0.0, min(pos if decode_from is None else decode_from, limit))
        self.size = self._stage_size()
        # Big frames cost more to draw, so they play at a lower frame rate to keep the window responsive
        self.fps = min(self.src_fps, 30.0 if self.size[0] * self.size[1] <= FULL_RATE_PIXELS else 20.0)
        self.q, self.pending = queue.Queue(maxsize=6), None
        self.playing, self.ended = play, False
        self.want_still = not play
        self._spawn_video()
        if play:
            self.t0 = time.monotonic() + (AUDIO_LAG if self._audio_wanted() else 0.0)
            self._spawn_audio(self.pos0)
        self.btn.configure(glyph="pause" if play else "play")
        self._ui(self.pos0, force=True)
        self._schedule()

    def _spawn_video(self):
        w, h = self.size
        vf = (f"fps={self.fps:.3f},scale={w}:{h}:force_original_aspect_ratio=decrease,"
              f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
        cmd = [FFMPEG, "-v", "error", "-nostdin", "-ss", f"{self.start_pos:.3f}", *core.ff_input(self.path), "-i", self.path,
               "-an", "-sn", "-dn", "-vf", vf, "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
        try:
            self.procv = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          stdin=subprocess.DEVNULL, bufsize=w * h * 3)
        except OSError as exc:
            self.procv = None
            return self.app.set_status(f"Couldn't start ffmpeg: {exc}", error=True)
        threading.Thread(target=self._reader, args=(self.gen, self.procv, self.q, w, h), daemon=True).start()

    def _reader(self, gen, proc, q, w, h):
        """Worker thread: read raw frames from ffmpeg and queue them (blocks when the queue is full)."""
        size, n = w * h * 3, 0

        def put(item):
            while gen == self.gen:
                try:
                    q.put(item, timeout=0.1)
                    return True
                except queue.Full:
                    continue
            return False
        while gen == self.gen:
            data = proc.stdout.read(size)
            if len(data) < size:
                break
            if not put((n, data)):
                return
            n += 1
        put((None, None))  # end of video

    def _spawn_audio(self, pos):
        self._kill(self.proca)
        self.proca = None
        if not self._audio_wanted():
            return
        cmd = [FFPLAY, "-nodisp", "-autoexit", "-loglevel", "quiet", "-vn", "-ss", f"{pos:.3f}",
               "-volume", str(int(self.vol.get())), *core.ff_input(self.path), self.path]
        try:
            self.proca = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL)
        except OSError:
            self.proca = None

    # ----- the display loop (UI thread) -----

    def _schedule(self):
        if self.tick_job is None:
            self.tick_job = self.app.root.after(5, self._tick)

    def _tick(self):
        self.tick_job = None
        if not self.loaded or not (self.playing or self.want_still):
            return
        pos = self.position()
        frame_data, eof = None, False
        while True:
            if self.pending is None:
                try:
                    self.pending = self.q.get_nowait()
                except queue.Empty:
                    break
            idx, data = self.pending
            if idx is None:
                eof = True
                break
            if self.want_still or self.start_pos + idx / self.fps <= pos:
                frame_data, self.pending = data, None  # newest frame that is due; older ones are skipped
                if self.want_still:
                    break
            else:
                break
        if frame_data is not None:
            self._show_frame(frame_data)
            self.want_still = False
        if self.playing:
            if eof and frame_data is None:
                return self._finished()
            self._ui(pos)
            # Wake up when the next frame is due, so the rest of the window gets time to respond
            delay = 6
            if self.pending is not None and self.pending[0] is not None:
                due = self.start_pos + self.pending[0] / self.fps
                delay = int((due - self.position()) * 1000) - 2
            self.tick_job = self.app.root.after(max(2, min(delay, 30)), self._tick)
        elif self.want_still:
            self.tick_job = self.app.root.after(20, self._tick)

    def _show_frame(self, data):
        w, h = self.size
        if HAVE_PIL:
            if not isinstance(self.photo, ImageTk.PhotoImage) or (self.photo.width(), self.photo.height()) != (w, h):
                self.photo = ImageTk.PhotoImage(Image.new("RGB", (w, h)), master=self.stage)
                self.label.configure(image=self.photo)
            self.photo.paste(Image.frombuffer("RGB", (w, h), data, "raw", "RGB", 0, 1))
        else:
            # width/height must be passed too, otherwise Tk keeps the old (tiny) image size
            self.photo.configure(width=w, height=h, data=b"P6\n%d %d\n255\n" % (w, h) + data)
        self.frames_shown += 1

    def _finished(self):
        self.playing, self.ended = False, True
        self._kill_all()
        self.pos0 = self.duration
        self.btn.configure(glyph="play")
        self._ui(self.duration, force=True)

    def _ui(self, pos, force=False):
        now = time.monotonic()
        if not force and now - self.last_ui < 0.2:
            return
        self.last_ui = now
        self.seek_bar.set(pos)
        self.t_cur.configure(text=fmt_clock(pos))

    # ----- controls -----

    def toggle(self):
        if not self.loaded:
            return
        if self.playing:
            self.pause()
        else:
            self.play()

    def play(self):
        if self.loaded:
            self._begin(0.0 if self.ended or self.pos0 >= self.duration - 0.15 else self.pos0, play=True)

    def pause(self):
        if not self.playing:
            return
        self.pos0 = self.position()
        self.playing = False
        self._kill_all()
        self.btn.configure(glyph="play")
        self._ui(self.pos0, force=True)

    def seek(self, pos):
        if self.loaded:
            self._begin(pos, play=self.playing)

    def _seek_drag(self, value):
        self.t_cur.configure(text=fmt_clock(value))

    def _seek_release(self, value):
        if self.loaded:
            self.seek(value)

    def toggle_mute(self):
        self.muted = not self.muted
        self.mute_btn.configure(glyph="mute" if self.muted else "volume")
        self._restart_audio()

    def _volume_changed(self, value):
        self.app.settings["volume"] = int(value)
        if self.muted and value >= 1:
            self.muted = False
            self.mute_btn.configure(glyph="volume")
        self._restart_audio()

    def _restart_audio(self):
        if self.loaded and self.playing:
            self.seek(self.position())  # restarts picture and sound together so they stay in step

    def _stage_resized(self, _event):
        if self.loaded and self.label.winfo_ismapped():
            if self.resize_job:
                self.app.root.after_cancel(self.resize_job)
            self.resize_job = self.app.root.after(350, self._apply_resize)

    def _apply_resize(self):
        self.resize_job = None
        if self.loaded and self._stage_size() != self.size:
            self.seek(self.position())


class PlayerWindow:
    """A larger, resizable video window. Space = play/pause, ←/→ = 5 s, Esc = close."""

    def __init__(self, app, path, info, pos=0.0, play=True):
        self.app = app
        self.top = top = tk.Toplevel(app.root)
        top.title(os.path.basename(path))
        top.configure(bg=C["stage"])
        top.geometry("960x640")
        top.minsize(520, 380)
        stage = tk.Frame(top, bg=C["stage"])
        stage.pack(fill="both", expand=True)
        holder = tk.Frame(top, bg=C["surface"])
        holder.pack(fill="x")
        self.player = VideoPlayer(app, stage, holder, popout=False)
        self.player.label.pack(fill="both", expand=True)
        self.player.bar.pack(fill="x", padx=20, pady=14)
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.bind("<Escape>", lambda _e: self.close())
        top.bind("<space>", lambda _e: self.player.toggle())
        top.bind("<Left>", lambda _e: self.player.seek(self.player.position() - 5))
        top.bind("<Right>", lambda _e: self.player.seek(self.player.position() + 5))
        app.player_windows.append(self)
        top.update_idletasks()
        top.focus_force()   # so Space, arrow keys and Esc work straight away
        self.player.load(path, info)
        self.player._begin(pos, play=play)

    def close(self):
        self.player.stop()
        if self in self.app.player_windows:
            self.app.player_windows.remove(self)
        self.top.destroy()


# ---------------------------------------------------------------------------------------------
# Automatic preview
# ---------------------------------------------------------------------------------------------

class Preview:
    """Shows an automatic preview and details for whatever is selected in the main browser."""

    def __init__(self, app, parent):
        self.app = app
        self.token = 0
        self._job = None
        self._img = None
        self._current = None

        self.outer, cardf = card(parent)
        self.outer.configure(width=PREVIEW_WIDTH)
        self.outer.pack_propagate(False)

        label(cardf, "Preview", "h2").pack(anchor="w", padx=20, pady=(18, 0))
        self.title = label(cardf, "", "h3", wraplength=PREVIEW_WIDTH - 44, justify="left", anchor="w")
        self.title.pack(fill="x", padx=20, pady=(8, 0))
        self.subtitle = label(cardf, "", "small", "muted", anchor="w")
        self.subtitle.pack(fill="x", padx=20, pady=(2, 12))

        self.stage = tk.Frame(cardf, bg=C["surface2"], highlightthickness=1, highlightbackground=C["border"],
                              width=200, height=110)
        self.stage.pack_propagate(False)
        self._img_src = None
        self._fit_job = None
        self.stage.bind("<Configure>", self._stage_resized, add="+")
        # All views are placed once and stacked on top of each other; showing one just raises it. Nothing is
        # unmapped and mapped again, which on macOS flashes a black box for a moment.
        self.img_label = tk.Label(self.stage, bg=C["surface2"])
        self.img_label.place(x=0, y=0, relwidth=1, relheight=1)
        self.text_frame = tk.Frame(self.stage, bg=C["surface2"])
        self.text_frame.place(x=0, y=0, relwidth=1, relheight=1)
        self.current = "msg"
        self.text = tk.Text(self.text_frame, wrap="word", font=F["mono_s"], bg=C["surface2"], fg=C["text"],
                            relief="flat", padx=12, pady=10, borderwidth=0, highlightthickness=0,
                            state="disabled", insertbackground=C["text"], selectbackground=C["select"])
        tscroll = kit.Scrollbar(self.text_frame, command=self.text.yview, bg=C["surface2"])
        self.text.configure(yscrollcommand=tscroll.set)
        tscroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.msg_holder = tk.Frame(self.stage, bg=C["surface2"])
        self.msg = kit.EmptyState(self.msg_holder, bg=C["surface2"])
        self.msg.set_wrap(PREVIEW_WIDTH - 110)
        self.msg.place(relx=0.5, rely=0.5, anchor="center")
        self.msg_holder.place(x=0, y=0, relwidth=1, relheight=1)
        self.player = VideoPlayer(app, self.stage, cardf)
        self.player.label.place(x=0, y=0, relwidth=1, relheight=1)

        self.details = frame(cardf)
        self.detail_values = {}
        for row, name in enumerate(("Kind", "Size", "Modified", "Where")):
            label(self.details, name, "caption", "muted").grid(row=row, column=0, sticky="nw", pady=3)
            value = label(self.details, "", "small", "text", wraplength=PREVIEW_WIDTH - 130, justify="left",
                          anchor="w")
            value.grid(row=row, column=1, sticky="nw", padx=(16, 0), pady=3)
            self.detail_values[name] = value
        self._where_full = ""
        kit.Tooltip(self.detail_values["Where"], lambda: self._where_full)
        self.actions = frame(cardf)
        self.btn_open = kit.Btn(self.actions, text="Open", glyph="external", size="sm", command=self._open,
                                bg=C["surface"])
        self.btn_reveal = kit.Btn(self.actions, text="Show in Finder", glyph="folder", size="sm",
                                  command=self._reveal, bg=C["surface"])
        # The buttons and details claim their space first (packed to the bottom); the picture area
        # takes whatever is left, so nothing is cut off in a short window.
        self.btn_open.pack(side="left")
        self.btn_reveal.pack(side="left", padx=(8, 0))
        self.actions.pack(side="bottom", fill="x", padx=20, pady=(10, 18))
        self.details.pack(side="bottom", fill="x", padx=20, pady=(14, 0))
        self.stage.pack(fill="both", expand=True, padx=20)
        self._empty()

    # ----- display helpers -----

    def _show(self, which):
        views = {"image": self.img_label, "text": self.text_frame, "msg": self.msg_holder,
                 "video": self.player.label}
        views[which].lift()
        self.current = which
        if which == "video":
            # The title already shows kind and size, so the details block makes room for a bigger picture
            self.details.pack_forget()
            self.player.bar.pack(side="bottom", fill="x", padx=20, pady=(12, 0), before=self.stage)
            return
        self.player.bar.pack_forget()
        self.details.pack(side="bottom", fill="x", padx=20, pady=(14, 0), before=self.stage)

    def _stage_resized(self, _event):
        if self._img_src is not None and self.current == "image":
            if self._fit_job:
                self.app.root.after_cancel(self._fit_job)
            self._fit_job = self.app.root.after(100, self._fit_image)

    def _fit_image(self):
        """Scale the preview picture down (never up) to fit the space it has."""
        self._fit_job = None
        src = self._img_src
        if src is None or self.current != "image":
            return
        aw, ah = max(self.stage.winfo_width() - 16, 8), max(self.stage.winfo_height() - 16, 8)
        k = max(math.ceil(src.width() / aw), math.ceil(src.height() / ah), 1)
        self._img = src.subsample(k) if k > 1 else src
        self.img_label.configure(image=self._img)

    def _message(self, glyph, title, text="", action=None, tint=None):
        self.msg.set(glyph, title, text, action, tint)
        self._show("msg")

    def _loading(self, title, text=""):
        self.msg.set_loading(title, text)
        self._show("msg")

    def _set_text(self, content):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)
        self._show("text")

    def _details(self, kind="", size="", modified="", where=""):
        self._where_full = where
        if where and " › " in where:
            side_title, _, path = where.partition(" › ")
            where = f"{side_title} › {short_path(path)}"
        for name, value in (("Kind", kind), ("Size", size), ("Modified", modified), ("Where", where)):
            self.detail_values[name].configure(text=value)

    def _buttons(self, openable, reveal=False):
        # Both stay in the layout all the time; showing or hiding only changes what is drawn
        self.btn_open.configure(visible=bool(openable))
        self.btn_reveal.configure(visible=bool(reveal))

    def _empty(self):
        self._current = None
        self.title.configure(text="Nothing selected")
        self.subtitle.configure(text="")
        self._details()
        self._message("image", "No file selected", "Click a file to see a preview here. Folders show how "
                                                    "many items they hold.")
        self.details.pack_forget()
        self._buttons(False)

    # ----- showing a selection -----

    def show(self, key, entries, force=False):
        self.token += 1
        token = self.token
        self.player.stop()
        self._img_src = None
        if self._job:
            self.app.root.after_cancel(self._job)
            self._job = None
        if not entries:
            return self._empty()
        side = self.app.sides[key]
        if len(entries) > 1:
            self._current = None
            total = sum(e["size"] or 0 for e in entries)
            self.title.configure(text=f"{len(entries)} items selected")
            self.subtitle.configure(text=fmt_size(total) if total else "")
            self._details("Multiple items", fmt_size(total) or "—", "—",
                          f"{side.title} › {parent_of(entries[0]['path'])}")
            names = "\n".join(f"•  {e['name']}" for e in entries[:60])
            if len(entries) > 60:
                names += f"\n… and {len(entries) - 60} more"
            self._set_text(names)
            self._buttons(False)
            return
        e = entries[0]
        self._current = (key, e)
        self.title.configure(text=e["name"])
        kind = kind_of(e["name"], e["is_dir"])
        size = "" if e["is_dir"] else fmt_size(e["size"])
        self.subtitle.configure(text=f"{kind}" + (f"  ·  {size}" if size else ""))
        self._details(kind, size or "—", e["modified"] or "—", f"{side.title} › {parent_of(e['path'])}")
        self._buttons(not e["is_dir"], reveal=key == "mac")
        self._loading("Loading preview…")
        if not CAN_PLAY_VIDEO and os.path.splitext(e["name"])[1].lower() in VIDEO_EXTS:
            self.app.set_status("Install ffmpeg to play videos inside the app:  brew install ffmpeg")
        self._job = self.app.root.after(160, lambda: self._start(token, key, e, force))

    def _start(self, token, key, e, force):
        self._job = None
        size_px = max(240, min(520, self.stage.winfo_width() - 24))
        app = self.app
        glyph = KIND_GLYPH[file_kind(e["name"], e["is_dir"])]

        def work():
            side = app.sides[key]
            if e["is_dir"]:
                return {"type": "folder", "count": side.count(e["path"])}
            ext = os.path.splitext(e["name"])[1].lower()
            if ext in VIDEO_EXTS and CAN_PLAY_VIDEO and key == "phone" and e["size"]:
                # Play straight from the phone: only the part being watched is read, whatever the size
                url = app.stream_url(e)
                info = probe_video(url)
                if info:
                    return {"type": "video", "path": url, "info": info}
            local = app.local_copy(key, e, force)
            if ext in VIDEO_EXTS and CAN_PLAY_VIDEO:
                if local is None:
                    return {"type": "video_large"}
                info = probe_video(local)
                if info:
                    return {"type": "video", "path": local, "info": info}
            if local is None:
                return {"type": "large"}
            if ext in TEXT_EXTS or (ext not in KNOWN_BINARY and (e["size"] or 0) <= 2 * 1024 * 1024):
                text = sniff_text(local)
                if text is not None:
                    return {"type": "text", "text": text, "cut": (e["size"] or 0) > core.PREVIEW_TEXT_BYTES}
            digest = hashlib.sha1(f"{key}|{e['path']}|{e['size']}|{e['mtime']}|{size_px}".encode()).hexdigest()[:16]
            png = make_thumbnail(local, str(app.cache / "thumbs" / digest), size_px)
            return {"type": "image", "path": png} if png else {"type": "none"}

        def done(result, error):
            if token != self.token:
                return
            if error:
                return self._message("alert", "Couldn't load a preview", str(error), tint=C["danger"])
            kind = result["type"]
            if kind == "folder":
                n = result["count"]
                self._message("folder", f"{n} item{'s' if n != 1 else ''} inside", "Double-click to open it.")
            elif kind == "text":
                content = result["text"] + ("\n\n… preview shows the first 64 KB" if result["cut"] else "")
                self._set_text(content)
            elif kind == "image":
                try:
                    img = tk.PhotoImage(file=result["path"])
                except tk.TclError:
                    return self._message(glyph, "No preview available", "This file can't be previewed.")
                self._img_src = img
                self._show("image")
                self.stage.update_idletasks()
                self._fit_image()
            elif kind == "video":
                self._show("video")
                self.stage.update_idletasks()
                self.player.load(result["path"], result["info"])
            elif kind == "video_large":
                self._message("film", "Large video", f"{fmt_size(e['size'])}. It has to be copied from the phone "
                                                     "before it can play.",
                              action=("▶  Play video", self._force))
            elif kind == "large":
                self._message(glyph, "Large file", f"{fmt_size(e['size'])}. Preview skipped to save time.",
                              action=("Preview anyway", self._force))
            else:
                self._message(glyph, "No preview available", "This type of file can't be previewed here.")
        app.run_bg(work, done)

    def _force(self):
        if self._current:
            key, e = self._current
            self.token += 1
            self._loading("Copying from the phone…" if key == "phone" else "Loading…", "Big files can take a moment.")
            self._start(self.token, key, e, True)

    def _open(self):
        if self._current:
            self.app.open_file(*self._current)

    def _reveal(self):
        if self._current and self._current[0] == "mac":
            subprocess.Popen(["open", "-R", self._current[1]["path"]])


# ---------------------------------------------------------------------------------------------
# Live copy progress (the main card in the History window)
# ---------------------------------------------------------------------------------------------

def fmt_rate(bytes_per_second):
    return f"{fmt_size(int(bytes_per_second))}/s" if bytes_per_second else ""


def fmt_duration(seconds):
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{max(seconds, 1)} s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {secs:02d} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min"


def fmt_left(seconds):
    if seconds is None:
        return ""
    if seconds < 5:
        return "A few seconds left"
    if seconds < 90:
        return f"{int(round(seconds))} s left"
    if seconds < 3600:
        return f"About {int(round(seconds / 60))} min left"
    return f"About {seconds / 3600:.1f} h left"


class TransferCard(tk.Frame):
    """Live progress of the copy that is running: a big bar, the percentage, speed, time left, what is
    being copied right now, and Pause / Cancel. When nothing is copying it says so."""

    SOFT = {"idle": "hover", "preparing": "accent_soft", "running": "accent_soft", "paused": "warning_soft",
            "done": "success_soft", "failed": "danger_soft", "cancelled": "hover"}
    TINT = {"idle": "muted", "preparing": "accent", "running": "accent", "paused": "warning",
            "done": "success", "failed": "danger", "cancelled": "muted"}

    def __init__(self, parent, app):
        super().__init__(parent, bg=C["bg"])
        self.app = app
        self._last = None
        S = C["surface"]
        outer, inner = card(self)
        outer.pack(fill="x")
        body = self._body = tk.Frame(inner, bg=S, padx=24, pady=20)
        body.pack(fill="x")
        top = tk.Frame(body, bg=S)
        top.pack(fill="x")
        self.disc = tk.Canvas(top, width=52, height=52, bg=S, bd=0, highlightthickness=0)
        self.disc.pack(side="left", padx=(0, 16))
        self.pct = tk.Label(top, text="", font=F["title"], bg=S, fg=C["text"], width=5, anchor="e")
        self.pct.pack(side="right")
        mid = tk.Frame(top, bg=S)
        mid.pack(side="left", fill="x", expand=True)
        self.title = label(mid, "", "h2", bg=S, anchor="w")
        self.title.pack(fill="x")
        self.sub = label(mid, "", "small", "muted", bg=S, anchor="w")
        self.sub.pack(fill="x", pady=(2, 0))
        self.bar = kit.TransferBar(body, height=14, bg=S)
        self.bar.pack(fill="x", pady=(18, 12))
        row = tk.Frame(body, bg=S)
        row.pack(fill="x")
        btns = tk.Frame(row, bg=S)
        btns.pack(side="right")
        self.btn_main = kit.Btn(btns, text="Pause", glyph="pause", size="sm", command=self._main_click, bg=S)
        self.btn_main.pack(side="left", padx=(0, 8))
        self.btn_cancel = kit.Btn(btns, text="Cancel", size="sm", command=app.cancel_copy, bg=S)
        self.btn_cancel.pack(side="left")
        self.stats = label(row, "", "small_b", "text2", bg=S, anchor="w")
        self.stats.pack(side="left")
        self.now = label(body, "", "small", "muted", bg=S, anchor="w")
        self.now.pack(fill="x", pady=(10, 0))
        qrow = tk.Frame(body, bg=S)
        qrow.pack(fill="x", pady=(8, 0))
        self.btn_clear = kit.Btn(qrow, text="", kind="ghost", size="sm", command=app.clear_queue, bg=S)
        self.btn_clear.configure(visible=False)
        self.btn_clear.pack(side="right")
        self.qlabel = label(qrow, "", "small", "text2", bg=S, anchor="w")
        self.qlabel.pack(side="left", fill="x", expand=True)
        self._qtext = None
        # with nothing copying, the card shrinks to its top line
        self._parts = [(self.bar, dict(fill="x", pady=(18, 12))), (row, dict(fill="x")),
                       (self.now, dict(fill="x", pady=(10, 0))), (qrow, dict(fill="x", pady=(8, 0)))]
        self._compact = False
        self.mode = "idle"
        self.idle()

    def _main_click(self):
        if self.mode == "done":
            self.app.show_copied()
        else:
            self.app.toggle_pause()

    def _set(self, mode, glyph, title, sub, pct, stats, now, fraction, main=None, cancel=False):
        key = (mode, glyph, title, sub, pct, stats, now, main, cancel)
        compact = mode == "idle"
        if compact != self._compact:
            self._compact = compact
            self._body.configure(pady=12 if compact else 20)
            area = getattr(self.app, "hist_card_area", None)
            if area is not None:
                if compact:
                    area.pack_forget()
                else:
                    area.pack(fill="x", pady=(14, 0), before=self.app.hist_list_outer)
            for widget, opts in self._parts:
                if compact:
                    widget.pack_forget()
                else:
                    widget.pack(**opts)
        if key != self._last:
            self._last = key
            self.mode = mode
            S = C["surface"]
            self.disc.delete("all")
            kit.round_rect(self.disc, 1, 1, 51, 51, 26, fill=C[self.SOFT[mode]], outline="")
            kit.draw_glyph(self.disc, glyph, 26, 26, 24, C[self.TINT[mode]], width=2.2)
            self.title.configure(text=title)
            self.sub.configure(text=sub)
            self.pct.configure(text=pct, fg=C[self.TINT[mode]] if mode in ("paused", "failed", "done") else C["text"])
            self.stats.configure(text=stats)
            self.now.configure(text=now)
            if main:
                self.btn_main.configure(text=main[0], glyph=main[1], visible=True, state=main[2])
            else:
                self.btn_main.configure(text="", glyph=None, visible=False)
            self.btn_cancel.configure(text="Cancel" if cancel else "", visible=cancel)
        self.bar.update_state(fraction, {"preparing": "running"}.get(mode, mode))

    def _queue(self):
        queue = self.app.pending
        text = ""
        if queue:
            names = [self.app.queue_label(r) for r in queue]
            text = "Up next:   " + "   ·   ".join(names[:3]) + (f"   ·   +{len(queue) - 3} more" if len(queue) > 3 else "")
        if text != self._qtext:
            self._qtext = text
            self.qlabel.configure(text=text)
            self.btn_clear.configure(text="Clear queue" if queue else "", visible=bool(queue))

    def idle(self):
        self._set("idle", "swap", "No copy in progress",
                  "Copies you start show their live progress here, with pause and cancel.", "", "", "", 0.0)
        self._queue()

    def show(self, job):
        self._show_job(job)
        self._queue()

    def _show_job(self, job):
        """Draw the current state of a CopyJob."""
        state, count = job.state, max(job.count, 1)
        words = "item" if count == 1 else "items"
        where = f"{job.direction}  ·  {job.destination}" if job.direction else job.destination
        frac = job.fraction()
        pct = f"{int(frac * 100)}%" if frac is not None else ""
        done, total = job.done_bytes(), job.total
        amount = (f"{fmt_size(done)} of {fmt_size(total)}" if total else fmt_size(done) if done else "")
        rate = fmt_rate(job.speed())
        now = f"Now copying  {job.name}   ·   {job.index} of {job.count}" if job.name and job.count > 1 else ""
        glyph = {"Mac → Phone": "send", "Phone → Mac": "download"}.get(job.direction, "copy")
        if state == "waiting":
            return self._set("paused", "alert", "Waiting for your choice", f"“{job.name}” already exists   ·   {where}",
                             "", "Answer the question in the window to carry on", "", None, cancel=True)
        if state == "reconnecting":
            waited = int(time.monotonic() - (job.lost_at or time.monotonic()))
            return self._set("paused", "refresh", "Connection lost · reconnecting…", where, pct,
                             "Turn the phone's Wi-Fi back on, or plug in the cable. The copy carries on by itself.",
                             f"Waiting for the phone  ·  {fmt_duration(waited)}" if waited >= 1 else
                             "Waiting for the phone", job.fraction(), cancel=True)
        if state == "preparing":
            return self._set("preparing", glyph, "Getting ready…", where, "", "Counting the files to copy", "",
                             None, main=("Pause", "pause", "disabled"), cancel=True)
        pause = ("Pause", "pause", "normal" if job.can_pause else "disabled")
        if state == "running":
            title = f"Copying {job.name}" if count == 1 and job.name else f"Copying {count} {words}"
            stats = "   ·   ".join(s for s in (amount, rate, fmt_left(job.seconds_left())) if s)
            return self._set("running", glyph, title, where, pct, stats, now, frac, main=pause, cancel=True)
        if state == "paused":
            return self._set("paused", "pause", "Paused", f"{where}   ·   press Resume to continue", pct,
                             amount, now, frac, main=("Resume", "play", "normal"), cancel=True)
        took = job.elapsed()
        average = fmt_rate(job.done_bytes() / took) if took > 0.5 and job.done_bytes() else ""
        detail = "   ·   ".join(s for s in (fmt_size(job.done_bytes()) if job.done_bytes() else "",
                                            fmt_duration(took), average + " average" if average else "") if s)
        extras = "   ·   ".join(s for s in (f"{job.replace_count} replaced" if job.replace_count else "",
                                              f"{job.skip_count} skipped" if job.skip_count else "") if s)
        if state == "done":
            title = (f"Copied {job.ok_count} {'item' if job.ok_count == 1 else 'items'}" if job.ok_count
                     else "Nothing copied")
            sub = "   ·   ".join(s for s in (where, extras) if s)
            main = ("Show files", "arrow_right", "normal") if job.ok_count else None
            return self._set("done", "check", title, sub, "100%", detail, "", 1.0, main=main)
        if state == "cancelled":
            return self._set("cancelled", "x", "Copy cancelled", where, pct, detail, "", frac)
        return self._set("failed", "alert", f"{job.fail_count} of {job.count} not copied", where, pct, detail, "", frac)


# ---------------------------------------------------------------------------------------------
# "This name already exists": replace, skip or keep both
# ---------------------------------------------------------------------------------------------

class ConflictSheet(tk.Frame):
    """Asks what to do when a file or folder with the same name is already in the destination.

    Shown inside the main window (like the Wi-Fi setup), kept in place and only raised or lowered.
    The choice goes back to the copy through a callback: callback(choice, apply_to_all) where choice
    is "replace", "skip", "both" or "cancel".
    """

    def __init__(self, app):
        super().__init__(app.root, bg=C["bg"])
        self.app = app
        self.visible = False
        self.callback = None
        self.remaining = 0
        S = C["surface"]
        outer, card_ = card(self)
        outer.place(relx=0.5, rely=0.5, anchor="center", width=680)
        body = tk.Frame(card_, bg=S, padx=30, pady=26)
        body.pack(fill="both", expand=True)
        top = tk.Frame(body, bg=S)
        top.pack(fill="x")
        self.disc = tk.Canvas(top, width=52, height=52, bg=S, bd=0, highlightthickness=0)
        kit.round_rect(self.disc, 1, 1, 51, 51, 26, fill=C["warning_soft"], outline="")
        kit.draw_glyph(self.disc, "alert", 26, 26, 24, C["warning"], width=2.2)
        self.disc.pack(side="left", padx=(0, 16))
        titles = tk.Frame(top, bg=S)
        titles.pack(side="left", fill="x", expand=True)
        self.title = label(titles, "", "h2", bg=S, anchor="w", justify="left", wraplength=560)
        self.title.pack(fill="x")
        self.sub = label(titles, "", "small", "muted", bg=S, anchor="w", justify="left", wraplength=560)
        self.sub.pack(fill="x", pady=(3, 0))

        panels = tk.Frame(body, bg=S)
        panels.pack(fill="x", pady=(20, 0))
        panels.grid_columnconfigure(0, weight=1, uniform="p")
        panels.grid_columnconfigure(1, weight=1, uniform="p")
        self.panel_old = self._panel(panels, 0, "ALREADY THERE")
        self.panel_new = self._panel(panels, 1, "YOU ARE COPYING")
        self.hint = label(body, "", "small_b", "text2", bg=S, anchor="w", justify="left", wraplength=620)
        self.hint.pack(fill="x", pady=(14, 0))
        self.warn = label(body, "", "small", "warning", bg=S, anchor="w", justify="left", wraplength=620)
        self.warn.pack(fill="x", pady=(4, 0))

        self.all_var = tk.BooleanVar(value=False)
        self.all_switch = kit.Switch(body, "Do this for the other clashes too", self.all_var, bg=S)
        self.all_switch.pack(anchor="w", pady=(14, 0))
        buttons = tk.Frame(body, bg=S)
        buttons.pack(fill="x", pady=(18, 0))
        self.buttons_row = buttons
        self.btn_both = kit.Btn(buttons, text="Keep both", kind="primary", command=lambda: self._answer("both"), bg=S)
        self.btn_both.pack(side="right")
        self.btn_replace = kit.Btn(buttons, text="Replace", kind="danger", command=lambda: self._answer("replace"), bg=S)
        self.btn_replace.pack(side="right", padx=(0, 8))
        self.btn_skip = kit.Btn(buttons, text="Skip", command=lambda: self._answer("skip"), bg=S)
        self.btn_skip.pack(side="right", padx=(0, 8))
        self.btn_stop = kit.Btn(buttons, text="Stop copying", kind="ghost", command=lambda: self._answer("cancel"), bg=S)
        self.btn_stop.pack(side="left")
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.lower()
        self.bind_all("<Return>", lambda _e: self._answer("both") if self.visible else None, add="+")
        self.bind_all("<Escape>", lambda _e: self._answer("cancel") if self.visible else None, add="+")

    def _panel(self, parent, column, heading):
        S = C["surface"]
        outer = tk.Frame(parent, bg=C["border"], padx=1, pady=1)
        outer.grid(row=0, column=column, sticky="nsew", padx=(0, 8) if column == 0 else (8, 0))
        inner = tk.Frame(outer, bg=C["bg"], padx=16, pady=14)
        inner.pack(fill="both", expand=True)
        label(inner, heading, "caption", "muted", bg=C["bg"], anchor="w").pack(fill="x")
        name = label(inner, "", "body_b", bg=C["bg"], anchor="w", justify="left", wraplength=250)
        name.pack(fill="x", pady=(6, 2))
        size = label(inner, "", "small", "text2", bg=C["bg"], anchor="w")
        size.pack(fill="x")
        when = label(inner, "", "small", "text2", bg=C["bg"], anchor="w")
        when.pack(fill="x")
        tag = label(inner, "", "small_b", "accent", bg=C["bg"], anchor="w")
        tag.pack(fill="x", pady=(6, 0))
        return {"name": name, "size": size, "when": when, "tag": tag}

    @staticmethod
    def _describe(info, entry_name):
        if not info:
            return entry_name, "Size unknown", "", None
        size = "Folder" if info["is_dir"] else fmt_size(info["size"] or 0)
        when = f"Modified {core.fmt_time(info['mtime'])}" if info["mtime"] else ""
        return entry_name, size, when, info["mtime"]

    def ask(self, item, existing, incoming, remaining, destination, callback):
        """Show the question. `remaining` is how many more clashes follow this one."""
        self.callback, self.remaining = callback, remaining
        name = item["name"]
        kind = "folder" if (existing or {}).get("is_dir") else "file"
        self.title.configure(text=f"“{name}” already exists")
        self.sub.configure(text=f"The folder {destination} already has a {kind} with this name. "
                                f"What should happen to the one you are copying?")
        for panel, info in ((self.panel_old, existing), (self.panel_new, incoming)):
            n, size, when, _ = self._describe(info, name)
            panel["name"].configure(text=n)
            panel["size"].configure(text=size)
            panel["when"].configure(text=when)
            panel["tag"].configure(text="")
        old_t, new_t = (existing or {}).get("mtime") or 0, (incoming or {}).get("mtime") or 0
        same_size = existing and incoming and existing.get("size") == incoming.get("size")
        if existing and incoming and existing["is_dir"] != incoming["is_dir"]:
            hint = "One of them is a folder and the other is a file."
        elif same_size and abs(old_t - new_t) <= 2:
            hint = "They look identical: same size and same date."
        elif old_t and new_t and old_t > new_t:
            hint = "The one already there is newer."
            self.panel_old["tag"].configure(text="Newer")
        elif old_t and new_t and new_t > old_t:
            hint = "The one you are copying is newer."
            self.panel_new["tag"].configure(text="Newer")
        else:
            hint = ""
        self.hint.configure(text=hint)
        self.warn.configure(text="Replacing a folder removes everything that is only in the old folder."
                            if kind == "folder" else "")
        self.all_var.set(False)
        if remaining > 0:
            self.all_switch.text = f"Do this for the other {remaining} clash{'es' if remaining != 1 else ''} too"
            self.all_switch.configure(width=kit.F["small"].measure(self.all_switch.text) + 54)
            self.all_switch.pack(anchor="w", pady=(14, 0), before=self.buttons_row)
            self.all_switch._draw()
        else:
            self.all_switch.pack_forget()
        self.visible = True
        self.app.root.deiconify()
        self.app.root.lift()
        self.lift()
        self.focus_set()
        self.app.set_status(f"“{name}” already exists. Choose what to do.")

    def _answer(self, choice):
        if not self.visible:
            return
        self.visible = False
        self.lower()
        cb, self.callback = self.callback, None
        if cb:
            cb(choice, bool(self.all_var.get()) and self.remaining > 0)


# ---------------------------------------------------------------------------------------------
# Connect over Wi-Fi
# ---------------------------------------------------------------------------------------------

class WifiSheet(tk.Frame):
    """Wi-Fi setup shown inside the main window (not a separate window, so nothing to drag or lag).

    Two ways to pair: scan a QR code with the phone, or type the 6-digit pairing code. Finding the
    phone is automatic (macOS Bonjour). If the phone's connect port can't be found by itself, the last
    step asks for it.

    It is created once at start-up, kept in place and only raised or lowered, like the loading
    overlay, because widgets that are mapped for the first time flash black on macOS. The three
    panes sit on top of each other and only one is raised at a time for the same reason.
    """

    IP_RE = re.compile(r"\d{1,3}(\.\d{1,3}){3}|\[?[0-9A-Fa-f]{0,4}(:[0-9A-Fa-f]{0,4}){2,7}\]?")   # IPv4 or IPv6
    QR_PX = 246

    def __init__(self, app):
        super().__init__(app.root, bg=C["bg"])
        self.app = app
        self.visible = self.busy = False
        self.mode, self.stage = "qr", "pair"
        self.pair_ip = ""
        self.qr_text = self.qr_name = self.qr_pw = ""
        self.gen = 0
        self.elapsed = 0.0
        self.tick_job = None
        self.found_before = False
        self.blocked = self.checking_net = False
        self.net_checked_at = 0.0
        self.tip_list = []
        S = C["surface"]
        outer, card_ = card(self)
        outer.place(relx=0.5, rely=0.5, anchor="center", width=660)
        body = tk.Frame(card_, bg=S, padx=30, pady=24)
        body.pack(fill="both", expand=True)
        label(body, "Connect your phone over Wi-Fi", "title", bg=S, anchor="w").pack(fill="x")
        label(body, "No cable needed. Your Mac and phone must be on the same Wi-Fi network. You only have "
                    "to do this once.", "small", "muted", bg=S, anchor="w", justify="left",
              wraplength=596).pack(fill="x", pady=(4, 14))
        self.seg = kit.Segmented(body, [("qr", "Scan QR code", "qr"), ("code", "Pairing code", "keypad")],
                                 self.set_mode, value="qr", bg=S)
        self.seg.pack(anchor="w", pady=(0, 14))

        stack = tk.Frame(body, bg=S)
        stack.pack(fill="both", expand=True)
        stack.grid_rowconfigure(0, weight=1)
        stack.grid_columnconfigure(0, weight=1)
        self.pane_qr, self.pane_code, self.pane_port = (tk.Frame(stack, bg=S) for _ in range(3))
        for pane in (self.pane_qr, self.pane_code, self.pane_port):
            pane.grid(row=0, column=0, sticky="nsew")
        self._build_qr(self.pane_qr, S)
        self._build_code(self.pane_code, S)
        self._build_port(self.pane_port, S)

        self.status = tk.Label(body, text="", font=F["small"], bg=S, fg=C["muted"], anchor="w", justify="left",
                               wraplength=596)
        self.status.pack(fill="x", pady=(12, 0))
        buttons = tk.Frame(body, bg=S)
        buttons.pack(fill="x", pady=(14, 0))
        self.go = kit.Btn(buttons, text="Pair and connect", kind="primary", command=self.start, bg=S)
        self.go.pack(side="right")
        kit.Btn(buttons, text="Cancel", command=self.hide, bg=S).pack(side="right", padx=(0, 8))
        self.net_btn = kit.Btn(buttons, text="Open Local Network Settings", command=core.open_local_network_settings,
                               bg=S)
        self.net_btn.configure(visible=False)
        self.net_btn.pack(side="left")
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.lower()
        self.bind_all("<Escape>", lambda _e: self.hide() if self.visible else None, add="+")

    # ----- building the panes -----

    def _steps(self, parent, steps, wrap, bg):
        for num, text, hint in steps:
            row = tk.Frame(parent, bg=bg)
            row.pack(fill="x", pady=(0, 10))
            badge = tk.Canvas(row, width=26, height=26, bg=bg, bd=0, highlightthickness=0)
            kit.round_rect(badge, 1, 1, 25, 25, 13, fill=C["accent_soft"], outline="")
            badge.create_text(13, 13, text=num, font=F["small_b"], fill=C["accent_soft_text"])
            badge.pack(side="left", anchor="n", padx=(0, 12))
            col = tk.Frame(row, bg=bg)
            col.pack(side="left", fill="x", expand=True)
            label(col, text, "body", bg=bg, anchor="w", justify="left", wraplength=wrap).pack(fill="x")
            if hint:
                label(col, hint, "small", "muted", bg=bg, anchor="w", justify="left",
                      wraplength=wrap).pack(fill="x", pady=(2, 0))
            yield col

    def _build_qr(self, pane, S):
        frame_ = tk.Frame(pane, bg=C["border"], padx=1, pady=1)     # packed first so it always keeps its full size
        frame_.pack(side="right", anchor="n")
        self.qr = tk.Canvas(frame_, width=self.QR_PX, height=self.QR_PX, bg="#FFFFFF", bd=0, highlightthickness=0)
        self.qr.pack()
        left = tk.Frame(pane, bg=S)
        left.pack(side="left", fill="both", expand=True, padx=(0, 20))
        list(self._steps(left, [
            ("1", "On the phone, open Settings › Developer options and turn on “Wireless debugging”.",
             "No Developer options? Open Settings › About phone and tap “Build number” 7 times."),
            ("2", "Tap “Pair device with QR code”. The phone’s camera opens.", ""),
            ("3", "Point the camera at this code. Pairing starts by itself.", "")], 268, S))

    def _build_code(self, pane, S):
        cols = list(self._steps(pane, [
            ("1", "On the phone, open Settings › Developer options and turn on “Wireless debugging”.",
             "No Developer options? Open Settings › About phone and tap “Build number” 7 times."),
            ("2", "Tap “Pair device with pairing code”. Keep that screen open.", ""),
            ("3", "Type the 6-digit code shown there. Pairing starts by itself.", "")], 540, S))
        self.code = kit.Field(cols[2], placeholder="000000", font=F["title"], on_change=self._code_changed,
                              on_submit=self.start)
        self.code.configure(width=190)
        self.code.pack(anchor="w", pady=(8, 0))
        tk.Frame(pane, bg=C["border"], height=1).pack(fill="x", pady=(4, 10))
        self.addr_title = label(pane, "Phone address", "small_b", bg=S, anchor="w")
        self.addr_title.pack(fill="x")
        self.addr_hint = label(pane, "", "small", "muted", bg=S, anchor="w", justify="left", wraplength=596)
        self.addr_hint.pack(fill="x", pady=(0, 6))
        arow = tk.Frame(pane, bg=S)
        arow.pack(fill="x")
        self.ip = kit.Field(arow, placeholder="192.168.1.20", mono=True, on_change=self._addr_changed)
        self.ip.configure(width=230)
        self.ip.pack(side="left")
        label(arow, ":", "title", bg=S).pack(side="left", padx=6)
        self.port = kit.Field(arow, placeholder="port", mono=True, on_change=self._addr_changed)
        self.port.configure(width=110)
        self.port.pack(side="left")
        self.tips = tk.Frame(pane, bg=S)
        self.tips.pack(fill="x", pady=(8, 0))
        self.tip_btns = []
        for _ in range(2):
            b = kit.Btn(self.tips, text="", kind="ghost", size="sm", bg=S)
            b.configure(visible=False)
            b.pack(side="left", padx=(0, 8))
            self.tip_btns.append(b)

    def _build_port(self, pane, S):
        label(pane, "✓  Paired with your phone", "h2", "success", bg=S, anchor="w").pack(fill="x", pady=(2, 6))
        label(pane, "One last step. Wi-Fi debugging gives your phone a second number, the connection port. "
                    "Look at the top of the Wireless debugging screen, under “IP address & Port”, and type "
                    "the number after the colon.", "body", bg=S, anchor="w", justify="left",
              wraplength=596).pack(fill="x")
        row = tk.Frame(pane, bg=S)
        row.pack(fill="x", pady=(14, 0))
        self.ip_shown = label(row, "", "title", bg=S)
        self.ip_shown.pack(side="left")
        label(row, ":", "title", bg=S).pack(side="left", padx=6)
        self.cport = kit.Field(row, placeholder="port", mono=True, on_change=self._cport_changed,
                               on_submit=self.start)
        self.cport.configure(width=130)
        self.cport.pack(side="left")
        label(pane, "This number changes whenever Wireless debugging is switched off and on.", "small", "muted",
              bg=S, anchor="w").pack(fill="x", pady=(10, 0))

    # ----- showing and hiding -----

    def show(self):
        self.visible, self.busy = True, False
        self.gen += 1
        self.elapsed, self.found_before = 0.0, False
        self.mac_addr = getattr(self, "mac_addr", "")
        self.stage = "pair"
        self.code.set_text("", notify=False)
        self.port.set_text("", notify=False)
        self.cport.set_text("", notify=False)
        self.go.configure(state="normal")
        self._new_qr()
        self.set_mode(self.app.settings.get("wifi_mode", "qr"))
        self.seg.set(self.mode)
        self._addr_note(False)
        self._set_blocked(False)
        core.BONJOUR.start()
        self.lift()
        self._check_net()
        serial = self.app.sides["phone"].serial
        last = self.app.settings.get("wifi_ip", "")
        if last and not self.ip.text:
            self.ip.set_text(last, notify=False)

        def work():
            return core.suggest_ips(serial, last), core.mac_ip()

        def done(result, _err):
            if not self.visible or not result:
                return
            tips, mac = result
            self.mac_addr = mac or ""
            self.tip_list = tips
            if not self.ip.text:
                if tips:
                    self.ip.set_text(tips[0][0], notify=False)
                elif mac:
                    self.ip.set_text(mac.rsplit(".", 1)[0] + ".", notify=False)
                    self.ip.entry.icursor("end")
            self._refresh_tips()
        self.app.run_bg(work, done)
        if self.tick_job:
            self.app.root.after_cancel(self.tick_job)
        self.tick_job = self.app.root.after(300, self._tick)

    def hide(self):
        self.visible = False
        self.gen += 1
        if self.tick_job:
            self.app.root.after_cancel(self.tick_job)
            self.tick_job = None
        core.BONJOUR.stop()
        self.lower()

    def set_mode(self, mode):
        self.mode = mode
        self.app.settings["wifi_mode"] = mode
        if self.stage == "port":
            return
        self.seg.set(mode)
        (self.pane_qr if mode == "qr" else self.pane_code).tkraise()
        self.go.configure(visible=mode == "code", text="Pair and connect")
        if mode == "code":
            self.code.entry.focus_set()
        if self.blocked:
            self._say(core.LOCAL_NETWORK_BLOCKED, "danger")
        else:
            self._say("Looking for your phone…" if mode == "code" else "Waiting for your phone to scan the code…")

    # ----- QR code -----

    def _new_qr(self):
        self.qr_text, self.qr_name, self.qr_pw = core.qr_pairing()
        matrix = core.qr_matrix(self.qr_text)
        n = len(matrix)
        cell = self.QR_PX // (n + 8)
        off = (self.QR_PX - cell * n) // 2
        self.qr.delete("all")
        for y, row in enumerate(matrix):
            for x, dark in enumerate(row):
                if dark:
                    self.qr.create_rectangle(off + x * cell, off + y * cell, off + (x + 1) * cell,
                                             off + (y + 1) * cell, fill="#000000", outline="")

    # ----- small helpers -----

    def _say(self, text, kind="muted"):
        self.status.configure(text=text, fg=C[kind])

    def _addr_note(self, found):
        if found:
            self.addr_title.configure(text="Phone address  ✓")
            self.addr_hint.configure(text="Found your phone automatically. Nothing to type here.")
        else:
            self.addr_title.configure(text="Phone address")
            self.addr_hint.configure(text="Filled in automatically when the pairing screen is open. If it stays "
                                          "empty, type the numbers from “IP address & Port” on the phone.")

    def _address(self):
        ip, port = self.ip.text.strip(), self.port.text.strip()
        if self.IP_RE.fullmatch(ip) and port.isdigit() and 2 <= len(port) <= 5:
            return core.join_addr(ip, port)
        return ""

    def _refresh_tips(self):
        """Offer each suggested address as a button, except the one already typed in."""
        shown = [(a, why) for a, why in self.tip_list if a != self.ip.text.strip()]
        for b, (addr, why) in zip(self.tip_btns, shown):
            b.configure(text=f"Use {addr}  ·  {why}", visible=True, command=lambda a=addr: self.ip.set_text(a))
        for b in self.tip_btns[len(shown):]:
            b.configure(visible=False)

    def _addr_changed(self):
        self._refresh_tips()
        self._maybe_auto()

    def _code_changed(self):
        digits = "".join(ch for ch in self.code.text if ch.isdigit())
        if digits != self.code.text:
            self.code.set_text(digits, notify=False)
        self._maybe_auto()

    def _cport_changed(self):
        digits = "".join(ch for ch in self.cport.text if ch.isdigit())
        if digits != self.cport.text:
            self.cport.set_text(digits, notify=False)
        if self.stage == "port" and len(digits) == 5 and not self.busy:
            self.start()

    def _maybe_auto(self):
        """Start pairing the moment the code is complete: the phone's code only lasts a short while."""
        if (self.visible and self.stage == "pair" and self.mode == "code" and not self.busy
                and re.fullmatch(r"\d{6}", self.code.text) and self._address()):
            self.start()

    # ----- finding the phone (checked often, it only reads what Bonjour already found) -----

    def _tick(self):
        self.tick_job = None
        if not self.visible:
            return
        self.elapsed += 0.7
        if self.blocked:
            if time.monotonic() - self.net_checked_at > 3:
                self._check_net()            # cleared as soon as the user turns the setting on
        elif self.stage == "pair" and not self.busy:
            snap = core.BONJOUR.snapshot()
            pairing = snap["pairing"]
            if self.mode == "qr":
                hit = next((addr for name, addr in pairing if name == self.qr_name), None)
                if hit:
                    self._pair(hit, self.qr_pw, True)
                elif self.elapsed > 14 and not pairing:
                    self._say(self._not_found_text(qr=True), "warning")
                else:
                    self._say("Waiting for your phone to scan the code…")
            else:
                if pairing:
                    self.found_before = True
                    name, addr = pairing[0]
                    host, port = core.split_addr(addr)
                    if (self.ip.text, self.port.text) != (host, port):
                        self.ip.set_text(host, notify=False)
                        self.port.set_text(port, notify=False)
                        self._refresh_tips()
                    self._addr_note(True)
                    self._say("✓ Found your phone. Type the code from the pairing screen.", "success")
                    self._maybe_auto()
                elif self.found_before:
                    self.found_before = False
                    self._addr_note(False)
                    self._say("The pairing screen closed. Tap “Pair device with pairing code” again.", "warning")
                elif self.elapsed > 14:
                    # (an old announcement of the phone can linger on the network after it left, so only a
                    # live pairing screen counts as "seen")
                    self._say(self._not_found_text(qr=False), "warning")
        self.tick_job = self.app.root.after(700, self._tick)

    def _not_found_text(self, qr):
        """What to check when no pairing screen shows up on the network, with this Mac's own address."""
        screen = "Pair device with QR code" if qr else "Pair device with pairing code"
        net = ""
        if self.mac_addr:
            prefix = self.mac_addr.rsplit(".", 1)[0] + "."
            net = (f" This Mac is {self.mac_addr}, so the phone’s IP under Wireless debugging should also start "
                   f"with {prefix[:-1]}.")
        tail = "" if qr else " Or type the IP address and port shown on the phone into Phone address."
        return (f"Can’t see the phone yet. Keep “{screen}” open on the phone, and check it is on the same Wi-Fi "
                f"(not mobile data, a guest network or a VPN).{net}{tail}")

    # ----- macOS Local Network permission -----

    def _check_net(self):
        """Ask (in the background) whether macOS lets Phone Copy reach the Wi-Fi network at all."""
        if self.checking_net:
            return
        self.checking_net = True
        gen = self.gen

        def done(blocked, _err):
            self.checking_net = False
            self.net_checked_at = time.monotonic()
            if self.visible and gen == self.gen and blocked is not None:
                self._set_blocked(bool(blocked))
        self.app.run_bg(core.local_network_blocked, done)

    def _set_blocked(self, blocked):
        was = self.blocked
        self.blocked = blocked
        self.net_btn.configure(visible=blocked)
        if blocked:
            self._say(core.LOCAL_NETWORK_BLOCKED, "danger")
        elif was:
            self.elapsed = 0.0
            # an adb service started while blocked may keep failing: start a fresh one
            self.app.run_bg(core.restart_adb, lambda _r, _e: None)
            self._say("✓ Phone Copy can reach your Wi-Fi network now.", "success")

    # ----- pairing and connecting -----

    def start(self):
        """The button (or Return): pair with the typed code, or connect with the typed port."""
        if self.busy or not self.visible:
            return
        if self.stage == "port":
            port = self.cport.text.strip()
            if not (port.isdigit() and 2 <= len(port) <= 5):
                return self._say("Type the connection port (the number after the colon).", "danger")
            return self._connect(core.join_addr(self.pair_ip, port))
        code = self.code.text.replace(" ", "")
        if not re.fullmatch(r"\d{6}", code):
            return self._say("Type the 6-digit pairing code from the phone first.", "danger")
        address = self._address()
        if not address:
            return self._say("Type the phone’s address first (the IP and port on the pairing screen).", "danger")
        self._pair(address, code, False)

    def _pair(self, address, secret, any_secret):
        self.busy = True
        gen = self.gen
        self.go.configure(state="disabled")
        self._say("Pairing… keep the phone screen on.")
        ip = core.split_addr(address)[0]
        snap = core.BONJOUR.snapshot()
        pair_name = next((n for n, a in snap["pairing"] if a == address), None)
        phone_hosts = {h.lower() for h in (core.BONJOUR.hosts_of(pair_name) if pair_name else [])} | {ip.lower()}

        def work():
            ok, message = core.wifi_pair(address, secret, any_secret)
            if not ok:
                return {"state": "blocked" if core.local_network_blocked() else "fail", "message": message}
            end = time.monotonic() + 9
            while time.monotonic() < end:           # let adb connect by itself, or use what Bonjour finds
                online = core.wireless_phone()
                if online:
                    return {"state": "ok", "model": online[1], "ip": ip}
                for name, addr in core.BONJOUR.snapshot()["connect"]:
                    hosts = {h.lower() for h in core.BONJOUR.hosts_of(name)} | {core.split_addr(addr)[0].lower()}
                    if hosts & phone_hosts and core.wifi_connect(addr)[0]:
                        online = core.wifi_wait_online(5)
                        if online:
                            return {"state": "ok", "model": online[1], "ip": ip}
                time.sleep(0.8)
            return {"state": "port", "ip": ip}

        self.app.run_bg(work, lambda r, e: self._after(gen, r, e))

    def _connect(self, address):
        self.busy = True
        gen = self.gen
        self.go.configure(state="disabled")
        self._say("Connecting…")
        ip = core.split_addr(address)[0]

        def work():
            ok, message = core.wifi_connect(address)
            online = core.wifi_wait_online(6) if ok else None
            if online:
                return {"state": "ok", "model": online[1], "ip": ip}
            if core.local_network_blocked():
                return {"state": "blocked"}
            return {"state": "portfail", "message": "Couldn’t connect with that port. Check the number at the top "
                                                    "of the Wireless debugging screen (it changes when you switch "
                                                    "Wireless debugging off and on)."}
        self.app.run_bg(work, lambda r, e: self._after(gen, r, e))

    def _after(self, gen, result, error):
        self.busy = False
        if not self.visible or gen != self.gen:
            return
        self.go.configure(state="normal")
        state = "fail" if error else result["state"]
        if state == "ok":
            self.app.settings["wifi_ip"] = result["ip"]
            save_json(core.SETTINGS_FILE, self.app.settings)
            self._say(f"✓ {result['model']} is connected over Wi-Fi.", "success")
            self.app.check_phone(force=True)
            self.app.root.after(900, self.hide)
        elif state == "port":
            self.stage, self.pair_ip = "port", result["ip"]
            self.ip_shown.configure(text=result["ip"])
            self.pane_port.tkraise()
            self.go.configure(visible=True, text="Connect")
            self._say("Paired. One more number needed.", "success")
            self.cport.entry.focus_set()
        elif state == "blocked":
            self.code.set_text("", notify=False)
            self.net_checked_at = time.monotonic()
            self._set_blocked(True)
            if self.mode == "qr" and self.stage == "pair":
                self._new_qr()              # a QR code is single-use
        elif state == "portfail":
            self._say(result["message"], "danger")
            self.cport.set_text("", notify=False)
            self.cport.entry.focus_set()
        else:
            self._say(str(error) if error else result["message"], "danger")
            self.code.set_text("", notify=False)
            if self.mode == "qr":
                self._new_qr()              # a QR code is single-use: show a fresh one
                self._say(result.get("message", "") + "  A new code is showing.", "danger")
            else:
                self.code.entry.focus_set()


# ---------------------------------------------------------------------------------------------
# Destination picker
# ---------------------------------------------------------------------------------------------

class DestinationDialog:
    """Modal window to choose where to copy to: Mac or Phone, then any folder."""

    def __init__(self, app, src_key, items):
        self.app, self.src_key, self.items = app, src_key, items
        self.top = top = tk.Toplevel(app.root)
        top.title("Copy to…")
        top.configure(bg=C["bg"])
        top.transient(app.root)
        w, h = 900, 680
        x = app.root.winfo_rootx() + max(0, (app.root.winfo_width() - w) // 2)
        y = app.root.winfo_rooty() + max(0, (app.root.winfo_height() - h) // 3)
        top.geometry(f"{w}x{h}+{x}+{y}")
        top.minsize(760, 560)

        head = frame(top)
        head.pack(fill="x")
        inner = frame(head)
        inner.pack(fill="x", padx=24, pady=(18, 16))
        label(inner, "Choose where to copy", "title", anchor="w").pack(fill="x")
        names = ", ".join(i["name"] for i in items[:3]) + (f" and {len(items) - 3} more" if len(items) > 3 else "")
        total = sum(i["size"] or 0 for i in items)
        count = f"{len(items)} item{'s' if len(items) != 1 else ''}"
        label(inner, f"{count} from {app.sides[src_key].title}  ·  {names}" + (f"  ·  {fmt_size(total)}" if total else ""),
              "small", "muted", anchor="w", justify="left", wraplength=w - 60).pack(fill="x", pady=(4, 0))
        tk.Frame(top, bg=C["border"], height=1).pack(fill="x")

        foot = tk.Frame(top, bg=C["bg"])
        foot.pack(side="bottom", fill="x", padx=24, pady=(14, 18))
        self.dest_label = label(foot, "", "small", "muted", bg=C["bg"], anchor="w", justify="left",
                                wraplength=w - 420)
        self.dest_label.pack(side="left")
        self.btn_go = kit.Btn(foot, text="Copy here", kind="primary", glyph="send", command=self.confirm,
                              bg=C["bg"])
        self.btn_go.pack(side="right")
        kit.Btn(foot, text="Cancel", command=self.close, bg=C["bg"]).pack(side="right", padx=8)
        kit.Btn(foot, text="New folder…", glyph="folder_plus", command=lambda: app.new_folder(self.browser),
                bg=C["bg"]).pack(side="right")

        body = tk.Frame(top, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=24, pady=(16, 0))
        start = "phone" if src_key == "mac" and app.sides["phone"].ready() else (
            "mac" if src_key == "phone" else src_key)
        self.browser = Browser(app, body, key=start, prefix="dest_", folders_only=True, allow_search=False,
                               on_change=self._changed)
        self.browser.outer.pack(fill="both", expand=True)
        self.browser.set_side(start)

        top.protocol("WM_DELETE_WINDOW", self.close)
        top.bind("<Escape>", lambda _e: self.close())
        top.update_idletasks()
        try:
            top.grab_set()
        except tk.TclError:
            pass
        self._changed(self.browser)

    def _changed(self, browser):
        ok = bool(browser.side.ready() and browser.path)
        self.btn_go.configure(state="normal" if ok else "disabled")
        where = f"{browser.side.title} › {browser.path}" if ok else "Pick a folder"
        self.dest_label.configure(text=f"Copy into:  {where}")

    def confirm(self):
        b = self.browser
        if not (b.side.ready() and b.path):
            return
        key, dest = b.key, b.path
        self.close()
        self.app.transfer(self.src_key, key, self.items, dest)

    def close(self):
        self.browser.close()
        self.app.dialog = None
        try:
            self.top.grab_release()
        except tk.TclError:
            pass
        self.top.destroy()


# ---------------------------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------------------------

class App:
    def __init__(self, root):
        self.root = root
        self.settings = load_json(core.SETTINGS_FILE, {})
        kit.init(root, self.settings.get("appearance", "auto"))
        self.sides = {"mac": MacSide(), "phone": PhoneSide()}
        self.places = {"mac": self.sides["mac"].places(), "phone": []}
        self.phone_empty = ("phone", "Looking for your phone…", "", None, None)
        self.history = load_json(core.HISTORY_FILE, [])
        self.browsers = []
        self.player_windows = []
        self.clip = None
        self.dialog = None
        self.last_copy = None
        self.busy = False
        self.cancel = threading.Event()
        self.job = None
        self._phone_ok = False          # read by the drag and drop callbacks, which must not touch Tk
        self.pending = []
        self._job_after = None
        self._card_reset = None
        self.queue = queue.Queue()
        self.cache = Path(tempfile.mkdtemp(prefix="phonecopy-cache-"))       # private to this user (0700)
        for f in (core.SETTINGS_FILE, core.HISTORY_FILE):   # older versions saved these readable by everyone
            try:
                if f.exists():
                    os.chmod(f, 0o600)
            except OSError:
                pass
        self.thumbs = Thumbs(self)
        self.show_preview = tk.BooleanVar(value=self.settings.get("preview", True))
        self.phone_state = "unknown"
        self._wifi_hint = None        # the phone last connected over Wi-Fi: reconnect to it when it drops
        self._checking = False

        root.title("Phone Copy")
        root.geometry("1400x900+40+30")
        self._build()
        self.wifi = WifiSheet(self)
        self.conflict_sheet = ConflictSheet(self)
        self._menus()
        self._keys()
        root.update_idletasks()
        root.minsize(max(1120, min(root.winfo_reqwidth(), 1300)), 760)

        self.main.set_side(self.main.key)
        self._show_history()
        self._sync_buttons()
        self._drain()
        self._poll()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._drop_row = None
        self._hover, self._hover_queued = None, False
        self.drop_banner_visible = False
        self.drop_banner = tk.Label(root, text="", font=F["body_b"], padx=22, pady=11, bd=0)
        self.drop_banner.place(relx=0.5, rely=0.9, anchor="center")
        self.drop_banner.lower()                       # kept in place under the other widgets, raised while dragging
        self.dnd = macdnd.install(root, self.drag_hover, self.drag_leave, self.drag_drop)

    # ----- layout -----

    def _build(self):
        root = self.root
        header = frame(root)
        header.pack(fill="x")
        hin = frame(header)
        hin.pack(fill="x", padx=24, pady=14)
        mark = tk.Canvas(hin, width=44, height=44, bg=C["surface"], bd=0, highlightthickness=0)
        kit.round_rect(mark, 1, 1, 43, 43, 12, fill=C["accent"], outline="")
        kit.draw_glyph(mark, "swap", 22, 22, 24, C["on_accent"], width=2.2)
        mark.pack(side="left", padx=(0, 14))
        titles = frame(hin)
        titles.pack(side="left")
        label(titles, "Phone Copy", "title").pack(anchor="w")
        label(titles, "Browse, preview and copy files between your Mac and Android phone, by cable or Wi-Fi",
              "small", "muted").pack(anchor="w", pady=(1, 0))
        right = frame(hin)
        right.pack(side="right")
        self.chip = kit.Chip(right, bg=C["surface"])
        self.chip.set("Checking phone…", "neutral")
        self.chip.pack(side="left", padx=(0, 12))
        kit.Btn(right, text="Wi-Fi", command=self.connect_wifi, bg=C["surface"],
                tip="Connect the phone without a cable").pack(side="left", padx=(0, 8))
        kit.Btn(right, text="Reconnect", glyph="refresh", command=lambda: self.check_phone(force=True),
                bg=C["surface"], tip="Look for the phone again  ⌘R").pack(side="left")
        tk.Frame(root, bg=C["border"], height=1).pack(fill="x")

        # Toolbar
        bar = tk.Frame(root, bg=C["bg"])
        bar.pack(fill="x", padx=20, pady=(14, 0))
        self.btn_copyto = kit.Btn(bar, text="Copy to…", glyph="send", kind="primary", command=self.copy_to,
                                  bg=C["bg"], tip="Choose a destination  ⇧⌘C")
        self.btn_copyto.pack(side="left")
        self.btn_copy = kit.Btn(bar, text="Copy", glyph="copy", command=self.copy_selection, bg=C["bg"],
                                tip="Copy  ⌘C")
        self.btn_copy.pack(side="left", padx=(12, 6))
        self.btn_paste = kit.Btn(bar, text="Paste here", glyph="paste", command=self.paste, bg=C["bg"],
                                 tip="Paste into the open folder  ⌘V")
        self.btn_paste.pack(side="left", padx=6)
        tk.Frame(bar, bg=C["border2"], width=1, height=24).pack(side="left", padx=14)
        self.btn_new = kit.Btn(bar, text="New folder", glyph="folder_plus", command=self.new_folder, bg=C["bg"],
                               tip="New folder  ⌘N")
        self.btn_new.pack(side="left", padx=6)
        self.btn_rename = kit.Btn(bar, text="Rename", glyph="edit", command=self.rename, bg=C["bg"])
        self.btn_rename.pack(side="left", padx=6)
        self.btn_delete = kit.Btn(bar, text="Delete", glyph="trash", kind="danger", command=self.delete,
                                  bg=C["bg"], tip="Delete  ⌘⌫")
        self.btn_delete.pack(side="left", padx=6)
        steps = tk.Frame(bar, bg=C["bg"])
        steps.pack(side="right")
        for i, text in enumerate(("Browse and select", "Copy to…", "Choose destination")):
            if i:
                label(steps, "›", "small", "muted", bg=C["bg"]).pack(side="left", padx=8)
            label(steps, f"{i + 1}", "caption_b", "accent_soft_text", bg=C["accent_soft"], padx=6, pady=1).pack(side="left")
            label(steps, text, "small", "muted", bg=C["bg"]).pack(side="left", padx=(6, 0))

        # Clipboard bar: packed only while something is copied (directly into the window, so nothing
        # is left behind when it is hidden)
        self.clip_bar = tk.Frame(root, bg=C["accent_soft"])
        cin = tk.Frame(self.clip_bar, bg=C["accent_soft"])
        cin.pack(fill="x", padx=14, pady=8)
        self.clip_label = label(cin, "", "small", "accent_soft_text", bg=C["accent_soft"])
        self.clip_label.pack(side="left")
        kit.Btn(cin, text="Clear", kind="ghost", size="sm", command=self.clear_clip, bg=C["accent_soft"]).pack(side="right")

        body = self.body_frame = tk.Frame(root, bg=C["bg"])
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        saved = self.settings.get("side", "mac")
        self.main = Browser(self, body, key=saved if saved in ("mac", "phone") else "mac", on_select=self._on_select)
        self.main.outer.grid(row=0, column=0, sticky="nsew")
        self.preview = Preview(self, body)
        self.preview.outer.grid(row=0, column=1, sticky="ns", padx=(16, 0))
        if not self.show_preview.get():
            self.preview.outer.grid_remove()

        # History: a one-line bar here; the full table opens in its own window so it can never
        # squeeze the file list or the preview
        self.hist_outer, hist = card(root)
        head = tk.Frame(hist, bg=C["surface"], cursor="pointinghand")
        head.pack(fill="x", padx=16, pady=9)
        icon = tk.Canvas(head, width=24, height=26, bg=C["surface"], bd=0, highlightthickness=0)
        kit.draw_glyph(icon, "clock", 12, 13, 17, C["muted"])
        icon.pack(side="left")
        title = label(head, "History", "h2")
        title.pack(side="left", padx=(6, 14))
        self.hist_summary = label(head, "", "small", "muted")
        self.hist_summary.pack(side="left")
        self.hist_open_btn = kit.Btn(head, text="View all", glyph="arrow_right", kind="ghost", size="sm",
                                     command=self.toggle_history, bg=C["surface"])
        self.hist_open_btn.pack(side="right")
        for w in (head, icon, title, self.hist_summary):
            w.bind("<Button-1>", lambda _e: self.toggle_history())
        self._build_history_window()

        # Footer
        footer = tk.Frame(root, bg=C["bg"])
        fin = tk.Frame(footer, bg=C["bg"])
        fin.pack(fill="x", padx=24, pady=(10, 14))
        self.status_dot = tk.Canvas(fin, width=12, height=12, bg=C["bg"], bd=0, highlightthickness=0)
        self.status_dot.pack(side="left", padx=(0, 8))
        self.status = label(fin, "Ready", "small", "muted", bg=C["bg"])
        self.status.pack(side="left")
        self.btn_cancel = kit.Btn(fin, text="Cancel", size="sm", command=self.cancel_copy, bg=C["bg"])
        self.btn_pause = kit.Btn(fin, text="Pause", glyph="pause", size="sm", command=self.toggle_pause, bg=C["bg"])
        self.btn_details = kit.Btn(fin, text="Details", kind="ghost", size="sm", command=self.show_progress_window,
                                   bg=C["bg"], tip="Open the transfer window")
        self.progress = kit.TransferBar(fin, height=8, bg=C["bg"])
        self.progress.configure(width=200)
        self.pct_label = label(fin, "", "small_b", bg=C["bg"])
        self.btn_show = kit.Btn(fin, text="Show copied files", glyph="arrow_right", size="sm",
                                command=self.show_copied, bg=C["bg"])
        self._dot(C["muted"])

        # Bottom-up packing keeps the footer and history visible when the window is small
        footer.pack(side="bottom", fill="x")
        self.hist_outer.pack(side="bottom", fill="x", padx=20, pady=(14, 0))
        body.pack(fill="both", expand=True, padx=20, pady=(14, 0))

    def _menus(self):
        # Shortcuts are bound in _keys; they are listed in the labels instead of as menu
        # accelerators so that one key press can never run a command twice.
        bar = tk.Menu(self.root)
        f = tk.Menu(bar, tearoff=0)
        f.add_command(label="Copy to…   ⇧⌘C", command=self.copy_to)
        f.add_command(label="New Folder   ⌘N", command=self.new_folder)
        f.add_command(label="Connect Phone over Wi-Fi…", command=self.connect_wifi)
        f.add_command(label="Reconnect Phone", command=lambda: self.check_phone(force=True))
        f.add_separator()
        f.add_command(label="Clear History…", command=self.clear_history)
        bar.add_cascade(label="File", menu=f)
        e = tk.Menu(bar, tearoff=0)
        e.add_command(label="Copy   ⌘C", command=self.copy_selection)
        e.add_command(label="Paste Here   ⌘V", command=self.paste)
        e.add_command(label="Select All   ⌘A", command=self.select_all)
        e.add_separator()
        e.add_command(label="Rename…", command=self.rename)
        e.add_command(label="Delete…   ⌘⌫", command=self.delete)
        bar.add_cascade(label="Edit", menu=e)
        g = tk.Menu(bar, tearoff=0)
        g.add_command(label="This Mac   ⌘1", command=lambda: self.main.set_side("mac"))
        g.add_command(label="Phone   ⌘2", command=lambda: self.main.set_side("phone"))
        g.add_separator()
        g.add_command(label="Back   ⌘[", command=lambda: self.main.go_back())
        g.add_command(label="Enclosing Folder   ⌘↑", command=lambda: self.main.go_up())
        g.add_command(label="Type a Path…   ⌘L", command=lambda: self.main.pathbar.start_edit())
        g.add_command(label="Search   ⌘F", command=self.focus_search)
        g.add_command(label="Refresh   ⌘R", command=self.refresh_main)
        bar.add_cascade(label="Go", menu=g)
        v = tk.Menu(bar, tearoff=0)
        self.build_view_menu(v, self.main, menubar=True)
        v.add_separator()
        v.add_command(label="Transfer History   ⌘H", command=self.toggle_history)
        v.add_separator()
        self.appearance = tk.StringVar(value=self.settings.get("appearance", "auto"))
        for value, text in (("auto", "Appearance: Match System"), ("light", "Appearance: Light"),
                            ("dark", "Appearance: Dark")):
            v.add_radiobutton(label=text, variable=self.appearance, value=value, command=self.set_appearance)
        bar.add_cascade(label="View", menu=v)
        self.root.config(menu=bar)

    def build_view_menu(self, m, browser, menubar=False):
        """The view choices, shared by the View menu and the options button above the file list."""
        b = browser
        m.add_radiobutton(label="as List   ⌃⌘1", variable=b.view, value="list", command=lambda: b.set_view("list"))
        m.add_radiobutton(label="as Grid   ⌃⌘2", variable=b.view, value="grid", command=lambda: b.set_view("grid"))
        sizes = tk.Menu(m, tearoff=0)
        for key, text in (("s", "Small"), ("m", "Medium"), ("l", "Large")):
            sizes.add_radiobutton(label=text, variable=b.tile, value=key, command=lambda k=key: b.set_tile(k))
        sizes.add_separator()
        sizes.add_command(label="Bigger   ⌘+", command=lambda: b.set_tile("+"))
        sizes.add_command(label="Smaller   ⌘−", command=lambda: b.set_tile("-"))
        m.add_cascade(label="Grid Icon Size", menu=sizes)
        m.add_separator()
        sort = tk.Menu(m, tearoff=0)
        for key, text in (("name", "Name"), ("kind", "Kind"), ("size", "Size"), ("modified", "Date Modified")):
            sort.add_radiobutton(label=text, variable=b.sort_var, value=key, command=lambda k=key: b.set_sort(k))
        sort.add_separator()
        sort.add_radiobutton(label="Ascending", variable=b.desc, value=False, command=lambda: b.set_sort(descending=False))
        sort.add_radiobutton(label="Descending", variable=b.desc, value=True, command=lambda: b.set_sort(descending=True))
        sort.add_separator()
        sort.add_checkbutton(label="Folders First", variable=b.folders_first,
                             command=lambda: (b._save_view(), b.render(keep_selection=True)))
        m.add_cascade(label="Sort By", menu=sort)
        show = tk.Menu(m, tearoff=0)
        for key, (text, _kinds) in SHOW_KINDS.items():
            show.add_radiobutton(label=text, variable=b.show_kind, value=key, command=lambda k=key: b.set_show(k))
        m.add_cascade(label="Show", menu=show)
        m.add_separator()
        m.add_checkbutton(label="Hidden Files", variable=b.hidden, command=b.refresh)
        m.add_checkbutton(label="Preview Panel   ⌃⌘P", variable=self.show_preview, command=self.apply_preview)
        return m

    def toggle_preview(self):
        self.show_preview.set(not self.show_preview.get())
        self.apply_preview()

    def apply_preview(self):
        on = self.show_preview.get()
        if on:
            self.preview.outer.grid()
            self._on_select(self.main)
        else:
            self.preview.outer.grid_remove()
            self.preview.player.stop()
        self.settings["preview"] = on
        save_json(core.SETTINGS_FILE, self.settings)
        self.set_status("Preview panel shown." if on else "Preview panel hidden. Turn it back on with ⌃⌘P.")

    def _keys(self):
        r = self.root

        def wrap(fn, text_ok):
            def handler(_event):
                if self.dialog is not None:
                    return None
                if not text_ok and isinstance(r.focus_get(), (tk.Entry, ttk.Entry, tk.Text)):
                    return None  # let text boxes use their own copy / paste / select all
                fn()
                return "break"
            return handler

        for mod in ("Command", "Control"):
            for seq, fn, text_ok in (
                ("c", self.copy_selection, False), ("v", self.paste, False),
                ("a", self.select_all, False), ("BackSpace", self.delete, False),
                ("n", self.new_folder, True), ("f", self.focus_search, True),
                ("r", self.refresh_main, True), ("bracketleft", lambda: self.main.go_back(), True),
                ("Up", lambda: self.main.go_up(), True), ("l", lambda: self.main.pathbar.start_edit(), True),
                ("h", self.toggle_history, True),
                ("1", lambda: self.main.set_side("mac"), True),
                ("2", lambda: self.main.set_side("phone"), True),
                ("C", self.copy_to, True),
                ("equal", lambda: self.main.set_tile("+"), True), ("plus", lambda: self.main.set_tile("+"), True),
                ("minus", lambda: self.main.set_tile("-"), True),
            ):
                r.bind_all(f"<{mod}-{seq}>", wrap(fn, text_ok))
        for seq, fn in (("1", lambda: self.main.set_view("list")), ("2", lambda: self.main.set_view("grid")),
                        ("p", self.toggle_preview)):
            r.bind_all(f"<Control-Command-Key-{seq}>", wrap(fn, True))

    # ----- general -----

    def _dot(self, colour):
        self.status_dot.delete("all")
        self.status_dot.create_oval(2, 2, 10, 10, fill=colour, outline="")

    def set_status(self, text, error=False):
        self.status.configure(text=text, fg=C["danger"] if error else C["muted"])
        self._dot(C["danger"] if error else C["accent"] if self.busy else C["muted"])

    def run_bg(self, fn, done):
        """Run fn in a worker thread, then call done(result, error) on the UI thread."""
        def worker():
            try:
                result, error = fn(), None
            except Exception as exc:
                result, error = None, exc
            self.queue.put(lambda: done(result, error))
        threading.Thread(target=worker, daemon=True).start()

    def call_soon(self, fn):
        """Thread-safe: schedule fn to run on the UI thread."""
        self.queue.put(fn)

    def _drain(self):
        # Tk must only be touched from the UI thread; workers hand results over through this queue.
        try:
            while True:
                fn = self.queue.get_nowait()
                try:
                    fn()
                except Exception:  # one failing callback must never stop the others
                    traceback.print_exc()
        except queue.Empty:
            pass
        self._drain_job = self.root.after(30, self._drain)

    def stop_timers(self):
        """Cancel the background polling so the window can close cleanly."""
        if getattr(self, "_stream", None) is not None:
            self._stream.close()
            self._stream = None
        for job in (getattr(self, "_drain_job", None), getattr(self, "_poll_job", None)):
            if job:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass

    def _on_select(self, browser):
        if browser is self.main:
            if self.show_preview.get():          # a hidden preview doesn't load anything
                self.preview.show(browser.key, browser.selected())
            self._sync_buttons()

    def _sync_buttons(self):
        sel = self.main.selected() if hasattr(self, "main") else []
        on = lambda cond: "normal" if cond else "disabled"
        self.btn_copyto.configure(state=on(sel))          # a copy started while another runs waits in the queue
        self.btn_copy.configure(state=on(sel))
        self.btn_paste.configure(state=on(self.clip and self.main.side.ready() and self.main.path))
        self.btn_new.configure(state=on(self.main.side.ready() and self.main.path))
        self.btn_rename.configure(state=on(len(sel) == 1))
        self.btn_delete.configure(state=on(sel))

    def focus_search(self):
        if self.main.search is not None:
            self.main.search.focus()

    def refresh_main(self):
        self.main.refresh()
        self.check_phone()

    def select_all(self):
        tree = self.main.tree
        tree.selection_set(tree.get_children())

    def set_appearance(self):
        self.settings["appearance"] = self.appearance.get()
        save_json(core.SETTINGS_FILE, self.settings)
        self.set_status("Appearance saved. Restart Phone Copy to apply it.")

    def on_close(self):
        if self.busy and not messagebox.askyesno(
                "Copy in progress", "A copy is still running. Stop it and quit?", parent=self.root):
            return
        self.pending = []
        self.cancel.set()
        self.stop_timers()
        self.preview.player.stop()  # makes sure no ffmpeg / ffplay process is left running
        for win in list(self.player_windows):
            win.player.stop()
        self.settings["side"] = self.main.key
        save_json(core.SETTINGS_FILE, self.settings)
        shutil.rmtree(self.cache, ignore_errors=True)
        self.root.destroy()

    # ----- phone connection -----

    def _poll(self):
        self.check_phone()
        self._poll_job = self.root.after(POLL_MS, self._poll)

    def connect_wifi(self):
        self.wifi.show()

    def check_phone(self, force=False):
        if self._checking:
            return
        self._checking = True
        if force:
            self.set_status("Looking for your phone…")

        def find():
            hint = self._wifi_hint
            found = detect_phone()
            if found[2] != "device" and hint and self._reconnecting() and not self.busy:   # a copy reconnects by itself
                now = time.monotonic()
                if now >= hint.get("next", 0):
                    hint["next"] = now + (4 if now - hint["lost"] < 120 else 15)
                    if core.reconnect_wifi(hint["ip"], hint.get("hw", "")):
                        found = detect_phone()
            return found

        def done(result, error):
            self._checking = False
            if error:
                state, serial, model = "error", None, str(error)
            else:
                serial, model, st = result
                state = st or "none"
            key = (state, serial, self._reconnecting())
            if key != self.phone_state or force:
                self.phone_state = key
                self._apply_phone(state, serial, model)
        self.run_bg(find, done)

    RECONNECT_FOR = 30 * 60       # seconds the app keeps trying to get a dropped Wi-Fi phone back

    def _reconnecting(self):
        hint = self._wifi_hint
        return bool(hint and hint.get("lost") and time.monotonic() - hint["lost"] < self.RECONNECT_FOR)

    def _apply_phone(self, state, serial, model):
        side = self.sides["phone"]
        self._phone_ok = state == "device"
        if state == "device":
            side.serial, side.model = serial, model
            wifi = core.is_wifi(serial)
            self.chip.set(f"{model}  ·  " + ("Connected over Wi-Fi" if wifi else "Connected by USB"), "success")
            back = self._reconnecting()
            self.set_status(f"Reconnected to {model} over Wi-Fi." if back and wifi else f"{model} connected.")
            if back and self._wifi_hint and self._wifi_hint.get("hw"):
                side.hw_serial = self._wifi_hint["hw"]
            else:
                side.hw_serial = ""

            def got_hw(hw, _err):
                if hw and side.serial == serial:
                    side.hw_serial = hw
                    if self._wifi_hint:
                        self._wifi_hint["hw"] = hw
            self.run_bg(lambda: core.hardware_serial(serial), got_hw)
            if wifi:
                self._wifi_hint = {"model": model, "ip": side.last_ip or self.settings.get("wifi_ip", ""), "lost": None,
                                   "hw": side.hw_serial}
                side.last_ip = self._wifi_hint["ip"]

                def got_ips(ips, _err):
                    if ips and self._wifi_hint:
                        side.last_ips = ips
                        side.last_ip = ips[0]
                        self._wifi_hint["ip"] = ips               # IPv4 and IPv6: either may be the one that works
                        self.settings["wifi_ip"] = ips[0]
                        save_json(core.SETTINGS_FILE, self.settings)
                self.run_bg(lambda: core.phone_wifi_ips(serial), got_ips)
                if back and not self.wifi.visible:
                    core.BONJOUR.stop()            # only needed while looking for the phone
            else:
                self._wifi_hint = None

            def got_places(places, _err):
                self.places["phone"] = places or []
                for b in list(self.browsers):
                    b.refresh_places("phone")
            self.run_bg(side.places, got_places)
        else:
            side.serial = None
            self.places["phone"] = []
            if self.clip and self.clip["key"] == "phone":
                self.clear_clip()
            recheck = ("Check again", lambda: self.check_phone(force=True))
            wifi = ("Connect over Wi-Fi…", self.connect_wifi)
            hint = self._wifi_hint
            if hint and hint.get("lost") is None and state in ("none", "offline", "error"):
                hint["lost"] = time.monotonic()
                self.phone_state = (state, serial, True)
            if state in ("none", "offline", "error") and self._reconnecting():
                name = hint["model"] or "your phone"
                self.chip.set(f"Reconnecting to {name} over Wi-Fi…", "warning")
                self.phone_empty = ("refresh", f"Lost the Wi-Fi connection to {name}",
                                    "Phone Copy is reconnecting by itself. Make sure the phone's Wi-Fi is on and on "
                                    "the same network as this Mac. If Wireless debugging was switched off, turn it "
                                    "on again. Or plug in the cable.", [recheck, wifi], C["warning"])
            elif state == "unauthorized":
                self.chip.set("Allow USB debugging on the phone", "warning")
                self.phone_empty = ("alert", "Allow this Mac on your phone",
                                    "Unlock the phone and tap Allow on the “Allow USB debugging?” prompt.",
                                    recheck, C["warning"])
            elif state == "error":
                self.chip.set("adb problem", "danger")
                self.phone_empty = ("alert", "adb is not working", str(model), recheck, C["danger"])
            elif state == "none":
                self.chip.set("No phone connected", "neutral")
                self.phone_empty = ("phone", "No phone connected",
                                    "Plug in the USB cable and unlock the phone, or connect over Wi-Fi. "
                                    "It appears here automatically.", [wifi, recheck], None)
            else:
                self.chip.set(f"Phone is {state}", "warning")
                self.phone_empty = ("alert", f"The phone says “{state}”",
                                    "Unlock the phone. If it stays this way, unplug the cable and plug "
                                    "it in again, or connect over Wi-Fi.", [recheck, wifi], C["warning"])
        for b in list(self.browsers):
            b.phone_changed()
        self._sync_buttons()

    # ----- clipboard -----

    def copy_selection(self):
        items = self.main.selected()
        if not items:
            return self.set_status("Select one or more items to copy.", error=True)
        self.clip = {"key": self.main.key, "items": items}
        names = ", ".join(i["name"] for i in items[:3]) + ("…" if len(items) > 3 else "")
        count = f"{len(items)} item{'s' if len(items) != 1 else ''}"
        self.clip_label.configure(
            text=f"{count} copied from {self.main.side.title}:  {names}    ·    open the destination "
                 f"(This Mac or Phone) and press Paste here")
        self.clip_bar.pack(fill="x", padx=20, pady=(12, 0), before=self.body_frame)
        self.set_status(f"Copied {count}. Open the destination folder and press ⌘V or Paste here.")
        self._sync_buttons()

    def clear_clip(self):
        self.clip = None
        self.clip_bar.pack_forget()
        self._sync_buttons()

    def paste(self):
        if not self.clip:
            return self.set_status("Nothing to paste. Select items and press ⌘C first.", error=True)
        self.transfer(self.clip["key"], self.main.key, self.clip["items"], self.main.path)

    def copy_to(self):
        items = self.main.selected()
        if not items:
            return self.set_status("Select one or more items to copy first.", error=True)
        if self.dialog is None:
            self.dialog = DestinationDialog(self, self.main.key, items)

    # ----- copying -----

    def transfer(self, src_key, dst_key, items, dest_dir, callback=None):
        """Copy now, or add to the queue when another copy is already running.

        Returns True when the copy was started or queued. `callback(results, error)` is called when
        it has finished (or was removed from the queue)."""
        if not items:
            return False
        src, dst = self.sides[src_key], self.sides[dst_key]
        if not (src.ready() and dst.ready()):
            self.set_status("The phone is not connected.", error=True)
            return False
        if not dest_dir:
            self.set_status("Open a destination folder first.", error=True)
            return False
        request = (src_key, dst_key, list(items), dest_dir, callback)
        if self.busy:
            self.pending.append(request)
            waiting = len(self.pending)
            self.set_status(f"Added to the queue. {waiting} {'copy is' if waiting == 1 else 'copies are'} waiting.")
            self.transfer_card.show(self.job)
            return True
        self._start_transfer(request)
        return True

    @staticmethod
    def queue_label(request):
        dst_key, items = request[1], request[2]
        what = items[0]["name"] if len(items) == 1 else f"{len(items)} items"
        what = what if len(what) <= 30 else what[:28] + "…"
        return f"{what} → {'Phone' if dst_key == 'phone' else 'Mac'}"

    def clear_queue(self):
        n = len(self.pending)
        dropped, self.pending = self.pending, []
        for request in dropped:
            if request[4]:
                request[4](None, "Removed from the queue")
        self.transfer_card.show(self.job) if self.job and self.busy else self.transfer_card.idle()
        if n:
            self.set_status(f"Removed {n} waiting {'copy' if n == 1 else 'copies'} from the queue.")

    def _next_transfer(self):
        """Start the next waiting copy, if there is one."""
        while self.pending:
            request = self.pending.pop(0)
            src_key, dst_key = request[0], request[1]
            if not (self.sides[src_key].ready() and self.sides[dst_key].ready()):
                gone = [request] + self.pending
                dropped = len(gone)
                self.pending = []
                for r in gone:
                    if r[4]:
                        r[4](None, "The phone was disconnected")
                self.set_status(f"The phone was disconnected, so {dropped} waiting "
                                f"{'copy was' if dropped == 1 else 'copies were'} removed.", error=True)
                return
            return self._start_transfer(request)

    def _start_transfer(self, request):
        src_key, dst_key, items, dest_dir, callback = request
        src, dst = self.sides[src_key], self.sides[dst_key]
        self.cancel.clear()
        self.btn_show.pack_forget()
        names = {"mac": "Mac", "phone": "Phone"}
        direction = f"{names[src_key]} → {names[dst_key]}"
        src_dir = parent_of(items[0]["path"])
        if self._card_reset:
            self.root.after_cancel(self._card_reset)
            self._card_reset = None
        job = self.job = core.CopyJob(self.cancel, can_pause=not (src_key == "phone" and dst_key == "phone"),
                                      direction=direction, destination=short_path(dest_dir, 3))
        self._set_busy(True, len(items))
        self._job_tick()

        def progress(i, n, name):
            pass

        def finished(results, error):
            self._set_busy(False)
            self.transfer_card.show(job)
            self._card_reset = self.root.after(9000, self._card_idle)
            if error:
                return self.set_status(f"Copy failed: {error}", error=True)
            self._record(direction, src_key, dst_key, results, src_dir, dest_dir)
            saved = [r["saved_as"] for r in results if r["ok"]]
            if saved:
                self.last_copy = {"key": dst_key, "dir": dest_dir, "names": saved}
                self.btn_show.pack(side="right", padx=(0, 10))
                if self.main.key == dst_key and self.main.path == dest_dir:
                    self.main.refresh(select=saved)

        def done(results, error):
            try:
                finished(results, error)
            finally:
                if callback:
                    callback(results, error)
                self._next_transfer()
        self.run_bg(lambda: copy_items(src, dst, items, dest_dir, self.cancel, progress, job, self.ask_conflict), done)

    def ask_conflict(self, item, existing, incoming, remaining):
        """Called on the copy thread when a name already exists: asks in the window and waits for the answer."""
        done, out = threading.Event(), {}
        dest = short_path(self.job.destination, 2) if self.job else ""

        def show():
            self.conflict_sheet.ask(item, existing, incoming, remaining, dest,
                                    lambda choice, everywhere: (out.update(choice=choice, everywhere=everywhere), done.set()))
        self.call_soon(show)
        while not done.wait(0.3):
            if self.cancel.is_set():                     # the app is closing or the copy was cancelled
                self.call_soon(lambda: self.conflict_sheet._answer("cancel"))
                return "cancel", False
        return out["choice"], out["everywhere"]

    def _card_idle(self):
        self._card_reset = None
        if not self.busy:
            self.transfer_card.idle()

    def _set_busy(self, on, total=0):
        self.busy = on
        for w in (self.btn_cancel, self.btn_pause, self.btn_details, self.progress, self.pct_label):
            w.pack_forget()
        if on:
            self.btn_cancel.pack(side="right")
            self.btn_pause.pack(side="right", padx=(0, 8))
            self.btn_details.pack(side="right", padx=(0, 8))
            self.progress.pack(side="right", padx=12)
            self.pct_label.pack(side="right")
        self._sync_buttons()

    def _job_tick(self):
        """Refresh the progress shown in the History window and in the footer while a copy runs."""
        self._job_after = None
        job = self.job
        if job is None or not self.busy:
            return
        self.transfer_card.show(job)
        frac = job.fraction()
        mode = "paused" if job.state == "paused" else "running"
        self.progress.update_state(None if job.state == "preparing" else frac, mode)
        self.pct_label.configure(text=f"{int(frac * 100)}%" if frac is not None and job.state != "preparing" else "")
        self.btn_pause.configure(text="Resume" if job.paused else "Pause", glyph="play" if job.paused else "pause",
                                 state="normal" if job.can_pause and job.state != "preparing" else "disabled")
        if job.state == "preparing":
            self.set_status("Getting ready…")
        elif job.state == "waiting":
            self.set_status("Waiting for your choice…")
        elif job.state == "reconnecting":
            self.set_status("Connection to the phone lost. Reconnecting… the copy carries on by itself.", error=True)
        elif job.paused:
            self.set_status("Paused. Press Resume to continue.")
        else:
            rate = fmt_rate(job.speed())
            waiting = f"  ·  {len(self.pending)} waiting" if self.pending else ""
            self.set_status(f"Copying {job.index} of {job.count}  ·  {job.name}" + (f"  ·  {rate}" if rate else "") + waiting)
        self._job_after = self.root.after(150, self._job_tick)

    def toggle_pause(self):
        job = self.job
        if not job or not self.busy:
            return
        if job.paused:
            job.resume()
        elif not job.can_pause:
            self.set_status("Pausing isn't available for copies inside the phone.", error=True)
        else:
            job.pause()
        if self._job_after:
            self.root.after_cancel(self._job_after)
        self._job_tick()

    def show_progress_window(self):
        win = self.hist_win
        win.deiconify()
        win.lift()
        win.focus_force()

    # ----- drag and drop -----

    def _drop_target(self, x, y):
        """Where files dropped at window point (x, y) would go: (phone folder or None, tree row or None)."""
        phone = self.sides["phone"]
        if not phone.ready():
            return None, None
        browser = self.main
        folder = browser.state["phone"]["path"] or phone.default_path()      # the folder last shown on the phone
        row = None
        if browser.key == "phone":
            try:
                widget = self.root.winfo_containing(self.root.winfo_rootx() + int(x), self.root.winfo_rooty() + int(y))
            except (KeyError, tk.TclError):
                widget = None
            rid = None
            if widget is browser.tree:
                rid = browser.tree.identify_row(int(y) - browser.tree.winfo_rooty() + self.root.winfo_rooty())
            elif browser.grid is not None and widget is browser.grid.canvas:
                g = browser.grid.canvas
                rid = browser.grid.at(self.root.winfo_rootx() + int(x) - g.winfo_rootx(),
                                      self.root.winfo_rooty() + int(y) - g.winfo_rooty())
            if rid:
                entry = browser.rows.get(rid)
                if entry and entry["is_dir"] and not browser._loading:
                    folder, row = entry["path"], rid
        return folder, row

    def _mark_drop_row(self, row):
        tree = self.main.tree
        if row == self._drop_row:
            return
        for rid, add in ((self._drop_row, False), (row, True)):
            if rid and tree.exists(rid):
                tags = tuple(t for t in tree.item(rid, "tags") if t != "drop")
                tree.item(rid, tags=tags + ("drop",) if add else tags)
        self._drop_row = row
        if self.main.grid is not None:
            self.main.grid.mark_drop(row)

    # macOS calls these three from inside Tk's own event loop. They must NOT call Tk (tkinter would corrupt
    # its thread bookkeeping and crash on the next event), so they only note what happened and let the
    # normal queue, which Tk drains, do the drawing a moment later.

    def drag_hover(self, paths, x, y):
        """Files from Finder are being dragged over the window. Returns whether a drop would be accepted."""
        self._hover = (paths, x, y)
        if not self._hover_queued:
            self._hover_queued = True
            self.queue.put(self._show_hover)
        return self._phone_ok

    def drag_leave(self):
        self._hover = None
        self.queue.put(self._hide_drop)

    def drag_drop(self, paths, x, y):
        """Files from Finder were dropped on the window. Returns whether the drop is accepted."""
        self._hover = None
        self.queue.put(lambda: self._do_drop(paths, x, y))
        return self._phone_ok

    # ... the Tk side of the same three steps (runs from the queue, where Tk may be used)

    def _show_hover(self):
        self._hover_queued = False
        if self._hover is None:
            return
        paths, x, y = self._hover
        folder, row = self._drop_target(x, y)
        n = len(paths)
        what = f"{n} {'item' if n == 1 else 'items'}"
        if folder:
            text = f"Drop to copy {what} to Phone  ›  {short_path(folder, 2)}"
            self.drop_banner.configure(text=text, bg=C["accent"], fg=C["on_accent"])
        else:
            self.drop_banner.configure(text="Connect your phone first, then drop the files here",
                                       bg=C["warning_soft"], fg=C["warning"])
        self._mark_drop_row(row)
        self.drop_banner.lift()
        self.drop_banner_visible = True

    def _hide_drop(self):
        self._mark_drop_row(None)
        self.drop_banner.lower()
        self.drop_banner_visible = False

    @staticmethod
    def entry_for_path(path):
        info = os.stat(path)
        is_dir = os.path.isdir(path)
        return core.make_entry(os.path.basename(path.rstrip("/")) or path, is_dir, None if is_dir else info.st_size,
                               info.st_mtime, core.fmt_time(info.st_mtime), path, None)

    def _do_drop(self, paths, x, y):
        """Copy files dropped from Finder to the phone folder under the pointer."""
        self._hide_drop()
        folder, _row = self._drop_target(x, y)
        if not folder:
            return self.set_status("Connect your phone first, then drop the files again.", error=True)
        try:
            items = [self.entry_for_path(p) for p in paths]
        except OSError as exc:
            return self.set_status(f"Could not read the dropped files: {exc}", error=True)
        self.transfer("mac", "phone", items, folder)

    def begin_drag_out(self, entries):
        """Start dragging phone files out of the list; they are copied when dropped in Finder."""
        if not self.sides["phone"].ready():
            return False
        if macdnd.start_drag(entries, self._fetch_for_drag, self.root.title()):
            n = len(entries)
            self.set_status(f"Drop {n} {'item' if n == 1 else 'items'} on a Finder window or the Desktop to copy "
                            f"{'it' if n == 1 else 'them'} from the phone.")
            return True
        return False

    def _fetch_for_drag(self, entry, destination):
        """Runs on a background thread when Finder asks for a dragged file: copy it from the phone."""
        done, out = threading.Event(), {}

        def finished(results, error):
            if error or not results:
                out["message"] = str(error or "The copy was removed from the queue.")
            elif not results[0]["ok"]:
                out["message"] = results[0]["detail"] or "The file could not be copied."
            else:
                saved = os.path.join(os.path.dirname(destination), results[0]["saved_as"])
                if saved != destination and os.path.exists(saved) and not os.path.exists(destination):
                    os.replace(saved, destination)     # the name was taken, but Finder wants exactly this path
                out["ok"] = True
            done.set()

        def start():
            folder, name = os.path.split(destination)
            if not self.transfer("phone", "mac", [dict(entry, name=name)], folder, callback=finished):
                out["message"] = "The phone is not connected."
                done.set()
        self.call_soon(start)
        done.wait(timeout=6 * 3600)
        return bool(out.get("ok")), out.get("message", "")

    def cancel_copy(self):
        if self.job:
            self.job.stop()
        else:
            self.cancel.set()
        self.set_status("Cancelling…")

    def show_copied(self):
        if self.last_copy:
            c = self.last_copy
            self.main.set_side(c["key"], path=c["dir"], select=c["names"])
            self.btn_show.pack_forget()

    # ----- local copies of phone files (for preview and Open) -----

    def local_copy(self, key, entry, force=False):
        """Return a path on this Mac for the entry. Phone files are pulled into a temporary cache."""
        if key == "mac":
            return entry["path"]
        if not core.name_ok(entry["name"]):
            raise RuntimeError("this file name can't be used safely on the Mac")
        side = self.sides["phone"]
        digest = hashlib.sha1(f"{side.serial}|{entry['path']}|{entry['size']}|{entry['mtime']}".encode()).hexdigest()[:16]
        folder = self.cache / "phone" / digest
        target = folder / entry["name"]
        if target.exists():
            return str(target)
        if not force and (entry["size"] or 0) > core.PREVIEW_MAX_BYTES:
            return None
        self._trim_cache()
        folder.mkdir(parents=True, exist_ok=True)
        rc, out, err = adb("pull", entry["path"], str(target), serial=side.serial, timeout=900)
        if rc != 0:
            shutil.rmtree(folder, ignore_errors=True)
            raise RuntimeError(core.friendly_error(err or out, "Could not read the file from the phone"))
        core.quarantine(str(target))                     # from outside this Mac, like a download
        return str(target)

    def stream_url(self, entry):
        """A local web address that plays a phone file live, reading only what is watched."""
        if getattr(self, "_stream", None) is None:
            self._stream = core.PhoneStream()
        return self._stream.url(self.sides["phone"].serial, entry["path"], entry["size"])

    def _trim_cache(self):
        total = 0
        for dirpath, _, files in os.walk(self.cache):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    pass
        if total > core.CACHE_LIMIT_BYTES:
            for sub in ("phone", "thumbs"):
                shutil.rmtree(self.cache / sub, ignore_errors=True)

    def open_file(self, key, entry):
        self.set_status(f"Opening {entry['name']}…")

        def done(path, error):
            if error or not path:
                return self.set_status(f"Couldn't open {entry['name']}: {error}", error=True)
            if key == "phone" and (core.is_runnable(entry["name"]) or os.path.isdir(path)):
                # an app, script or shortcut from the phone could run code on this Mac: never start it from
                # here; show it in Finder, where macOS checks it (it is quarantined like a download)
                subprocess.Popen(["open", "-R", path])
                return self.set_status(f"“{entry['name']}” can run code, so it was shown in Finder instead of "
                                       "being opened. Only open it if you trust where it came from.", error=True)
            subprocess.Popen(["open", path])
            self.set_status(f"Opened {entry['name']}" + (" (temporary copy from the phone)" if key == "phone" else ""))
        self.run_bg(lambda: self.local_copy(key, entry, force=True), done)

    # ----- file actions -----

    def new_folder(self, browser=None):
        b = browser or self.main
        if not b.side.ready() or not b.path:
            return
        name = kit.ask_text(self.dialog.top if self.dialog else self.root, "New folder",
                            f"Create a folder in {b.path}", "New folder", ok="Create")
        if not name:
            return
        name = name.strip()
        if "/" in name:
            return self.set_status("Folder names can't contain “/”.", error=True)
        side, path = b.side, b.side.join(b.path, name)

        def done(_r, error):
            if error:
                return self.set_status(f"Couldn't create folder: {error}", error=True)
            b.navigate(b.path, push=False, select=[name])
        self.run_bg(lambda: side.mkdir(path), done)

    def rename(self):
        b = self.main
        sel = b.selected()
        if len(sel) != 1:
            return self.set_status("Select one item to rename.", error=True)
        e = sel[0]
        name = kit.ask_text(self.root, "Rename", f"Enter a new name for “{e['name']}”", e["name"], ok="Rename")
        if not name or name.strip() == e["name"]:
            return
        name = name.strip()
        if "/" in name:
            return self.set_status("Names can't contain “/”.", error=True)
        side = b.side

        def done(_r, error):
            if error:
                return self.set_status(f"Couldn't rename: {error}", error=True)
            b.navigate(parent_of(e["path"]), push=False, select=[name])
        self.run_bg(lambda: side.rename(e["path"], name), done)

    def delete(self):
        b = self.main
        sel = b.selected()
        if not sel:
            return
        what = f"“{sel[0]['name']}”" if len(sel) == 1 else f"{len(sel)} items"
        if b.key == "mac":
            ok = messagebox.askyesno("Move to Trash", f"Move {what} to the Trash?", parent=self.root)
        else:
            ok = messagebox.askyesno("Delete from phone",
                                     f"Permanently delete {what} from the phone?\n\nThis can't be undone.",
                                     icon="warning", parent=self.root)
        if not ok:
            return
        paths, side = [e["path"] for e in sel], b.side
        self.set_status(f"Deleting {what}…")

        def done(errors, error):
            if self.clip and self.clip["key"] == b.key and any(i["path"] in paths for i in self.clip["items"]):
                self.clear_clip()
            problems = errors or ([str(error)] if error else [])
            if problems:
                messagebox.showwarning("Some items were not deleted", "\n".join(problems[:6]), parent=self.root)
            else:
                self.set_status(f"Deleted {what}.")
            b.refresh()
        self.run_bg(lambda: side.delete(paths), done)

    def copy_path(self, path):
        self.root.clipboard_clear()
        self.root.clipboard_append(path)
        self.set_status(f"Copied path: {path}")

    def context_menu(self, browser, x, y):
        sel = browser.selected()
        m = tk.Menu(self.root, tearoff=0)
        if len(sel) == 1:
            m.add_command(label="Open", command=browser.open_selected)
            if browser.mode == "search":
                m.add_command(label="Show in Folder", command=lambda: browser.show_in_folder(sel[0]))
            m.add_separator()
        if sel:
            m.add_command(label="Copy to…   ⇧⌘C", command=self.copy_to)
            m.add_command(label="Copy   ⌘C", command=self.copy_selection)
        if self.clip:
            m.add_command(label="Paste Here   ⌘V", command=self.paste)
        if m.index("end") is not None and m.type("end") != "separator":
            m.add_separator()
        m.add_command(label="New Folder…", command=self.new_folder)
        if len(sel) == 1:
            m.add_command(label="Rename…", command=self.rename)
        if sel:
            m.add_command(label="Move to Trash…" if browser.key == "mac" else "Delete…", command=self.delete)
            m.add_separator()
            if browser.key == "mac":
                m.add_command(label="Show in Finder",
                              command=lambda: subprocess.Popen(["open", "-R", sel[0]["path"]]))
            m.add_command(label="Copy Path", command=lambda: self.copy_path(sel[0]["path"]))
        m.add_command(label="Refresh", command=browser.refresh)
        try:
            m.tk_popup(x, y)
        finally:
            m.grab_release()

    # ----- history -----

    HIST_SCOPES = [("all", "All", "swap"), ("to_phone", "To phone", "send"), ("to_mac", "To Mac", "download"),
                   ("failed", "Failed", "alert")]

    def _build_history_window(self):
        win = self.hist_win = tk.Toplevel(self.root)
        win.title("Transfer history")
        win.configure(bg=C["bg"])
        win.geometry("1240x820+90+50")
        win.minsize(980, 640)
        win.withdraw()
        win.protocol("WM_DELETE_WINDOW", win.withdraw)
        win.bind("<Escape>", lambda _e: win.withdraw())
        S = C["surface"]

        # header
        top = tk.Frame(win, bg=S)
        top.pack(fill="x")
        row = tk.Frame(top, bg=S)
        row.pack(fill="x", padx=24, pady=16)
        mark = tk.Canvas(row, width=40, height=40, bg=S, bd=0, highlightthickness=0)
        kit.round_rect(mark, 0, 0, 40, 40, 11, fill=C["accent_soft"], outline="")
        kit.draw_glyph(mark, "clock", 20, 20, 20, C["accent"])
        mark.pack(side="left", padx=(0, 14))
        titles = tk.Frame(row, bg=S)
        titles.pack(side="left")
        label(titles, "Transfer history", "h3", bg=S).pack(anchor="w")
        label(titles, "Everything copied between this Mac and your phone", "small", "muted", bg=S).pack(anchor="w")
        self.hist_clear = kit.Btn(row, text="Clear history", glyph="trash", kind="ghost", size="sm",
                                  command=self.clear_history, bg=S)
        self.hist_clear.pack(side="right")
        self.hist_export = kit.Btn(row, text="Export CSV…", glyph="export", size="sm", command=self.export_history,
                                   bg=S, tip="Save the history as a spreadsheet file")
        self.hist_export.pack(side="right", padx=(0, 8))
        tk.Frame(win, bg=C["border"], height=1).pack(fill="x")

        content = tk.Frame(win, bg=C["bg"])
        content.pack(fill="both", expand=True, padx=22, pady=(18, 18))

        # summary tiles
        stats = tk.Frame(content, bg=C["bg"])
        stats.pack(fill="x")
        self.hist_stats = {}
        for i, (key, caption, glyph, tint) in enumerate((
                ("count", "Transfers", "swap", "accent"), ("bytes", "Data copied", "download", "accent"),
                ("rate", "Success rate", "check", "success"), ("failed", "Failed", "alert", "danger"))):
            stats.columnconfigure(i, weight=1, uniform="stat")
            tile = kit.StatTile(stats, caption, glyph, tint)
            tile.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0 if i == 3 else 6))
            self.hist_stats[key] = tile

        # the live copy card only takes room while something is copying (or just finished)
        self.hist_card_area = tk.Frame(content, bg=C["bg"])
        self.transfer_card = TransferCard(self.hist_card_area, self)
        self.transfer_card.pack(fill="x")

        # the list with its toolbar and the details panel
        outer, box = card(content)
        outer.pack(fill="both", expand=True, pady=(14, 0))
        self.hist_list_outer = outer
        bar = tk.Frame(box, bg=S)
        bar.pack(fill="x", padx=16, pady=12)
        self.hist_scope = kit.Segmented(bar, self.HIST_SCOPES, lambda _v: self._show_history(), value="all", bg=S)
        self.hist_scope.pack(side="left")
        self.hist_filter = kit.Field(bar, placeholder="Search by name or folder", glyph="search", clearable=True,
                                     on_change=self._show_history)
        self.hist_filter.configure(width=300, height=36)
        self.hist_filter.pack_propagate(False)
        self.hist_filter.pack(side="right")
        tk.Frame(box, bg=C["border"], height=1).pack(fill="x")
        foot = tk.Frame(box, bg=S)
        foot.pack(side="bottom", fill="x")
        tk.Frame(foot, bg=C["border"], height=1).pack(fill="x")
        self.hist_count = label(foot, "", "caption", "muted", bg=S, anchor="w")
        self.hist_count.pack(fill="x", padx=16, pady=8)
        body = tk.Frame(box, bg=S)
        body.pack(fill="both", expand=True)

        self.hist_detail = tk.Frame(body, bg=C["surface2"], width=330)
        self.hist_detail.pack(side="right", fill="y")
        self.hist_detail.pack_propagate(False)
        tk.Frame(body, bg=C["border"], width=1).pack(side="right", fill="y")
        self._build_history_detail(self.hist_detail)

        wrap = tk.Frame(body, bg=S)
        wrap.pack(side="left", fill="both", expand=True)
        cols = ("status", "direction", "size", "to", "time")
        self.hist_tree = ttk.Treeview(wrap, columns=cols, show="tree headings", selectmode="browse",
                                      style="Hist.Treeview")
        self.hist_tree.heading("#0", text="Name", anchor="w")
        self.hist_tree.column("#0", width=300, minwidth=180, stretch=True)
        for c, text, width, anchor in (("status", "Result", 120, "w"), ("direction", "Direction", 120, "w"),
                                       ("size", "Size", 90, "e"), ("to", "Copied to", 180, "w"),
                                       ("time", "Time", 70, "w")):
            self.hist_tree.heading(c, text=text, anchor=anchor)
            self.hist_tree.column(c, width=width, minwidth=60, anchor=anchor, stretch=c == "to")
        self.hist_tree.tag_configure("fail", foreground=C["danger"])
        self.hist_tree.tag_configure("skip", foreground=C["muted"])
        self.hist_tree.tag_configure("day", font=F["caption_b"], foreground=C["muted"], background=C["surface2"])
        hs = kit.Scrollbar(wrap, command=self.hist_tree.yview, bg=S)
        self.hist_tree.configure(yscrollcommand=hs.set)
        hs.pack(side="right", fill="y")
        self.hist_tree.pack(side="left", fill="both", expand=True)
        self.hist_empty = kit.EmptyState(wrap, bg=S)
        self.hist_tree.bind("<<TreeviewSelect>>", lambda _e: self._show_history_detail())
        self.hist_tree.bind("<Double-1>", lambda _e: self.locate_history())
        self.hist_tree.bind("<Return>", lambda _e: self.locate_history())
        for seq in ("<Button-2>", "<Button-3>", "<Control-Button-1>"):
            self.hist_tree.bind(seq, self._history_menu)
        self.hist_rows = {}

    def _build_history_detail(self, panel):
        P = C["surface2"]
        self.hd_none = label(panel, "Select a transfer to see\nwhere it went and open it.", "small", "muted", bg=P,
                             justify="center")
        self.hd_none.place(relx=0.5, rely=0.4, anchor="center")
        box = self.hd_box = tk.Frame(panel, bg=P)
        head = tk.Frame(box, bg=P)
        head.pack(fill="x")
        self.hd_icon = tk.Label(head, bg=P, bd=0)
        self.hd_icon.pack(side="left", padx=(0, 12))
        self.hd_name = label(head, "", "h2", bg=P, anchor="w", justify="left", wraplength=230)
        self.hd_name.pack(side="left", fill="x", expand=True)
        self.hd_pill = label(box, "", "caption_b", padx=10, pady=3)
        self.hd_pill.pack(anchor="w", pady=(12, 14))
        self.hd_locate = kit.Btn(box, text="Show in Phone Copy", glyph="arrow_right", kind="primary", size="sm",
                                 command=self.locate_history, bg=P)
        self.hd_locate.pack(anchor="w")
        actions = tk.Frame(box, bg=P)
        actions.pack(fill="x", pady=(8, 18))
        self.hd_finder = kit.Btn(actions, text="Show in Finder", glyph="external", size="sm", bg=P,
                                 command=lambda: self._history_action("finder"))
        self.hd_finder.pack(side="left", padx=(0, 8))
        self.hd_path = kit.Btn(actions, text="Copy path", glyph="copy", size="sm", bg=P,
                               command=lambda: self._history_action("path"))
        self.hd_path.pack(side="left")
        fields = tk.Frame(box, bg=P)
        fields.pack(fill="x")
        self.hd_fields = {}
        for key, text in (("direction", "Direction"), ("size", "Size"), ("when", "Date"), ("from", "From"),
                          ("to", "Copied to"), ("detail", "Why it failed")):
            r = tk.Frame(fields, bg=P)
            r.pack(fill="x", pady=(0, 9))
            label(r, text.upper(), "caption_b", "muted", bg=P, anchor="w").pack(fill="x")
            v = label(r, "", "small", "text", bg=P, anchor="w", justify="left", wraplength=284)
            v.pack(fill="x", pady=(1, 0))
            self.hd_fields[key] = (r, v)
        self.hd_remove = kit.Btn(box, text="Remove from history", glyph="trash", kind="ghost", size="sm", bg=P,
                                 command=lambda: self._history_action("remove"))
        self.hd_remove.pack(anchor="w", pady=(6, 0))

    def _selected_history(self):
        sel = self.hist_tree.selection()
        return self.hist_rows.get(sel[0]) if sel else None

    def _history_action(self, what):
        h = self._selected_history()
        if not h:
            return
        key = self._hist_side_key(h)
        full = self.sides[key].join(h["to"], h["item"])
        if what == "finder" and key == "mac":
            subprocess.Popen(["open", "-R", full])
        elif what == "path":
            self.copy_path(full)
        elif what == "remove":
            self._remove_history(h)

    @staticmethod
    def _hist_status(h):
        """(short result, tone) for one history entry; tone is ok, skip or fail."""
        text = h.get("result") or ""
        if not h.get("ok", True):
            return "Failed", "fail"
        if text.startswith("↷"):
            return "Skipped", "skip"
        if "Replaced" in text:
            return "Replaced", "ok"
        if "Kept both" in text:
            return "Kept both", "ok"
        return "Copied", "ok"

    @staticmethod
    def _hist_kind(h):
        """File kind for the icon. Older entries don't say whether they were folders: no extension means folder."""
        is_dir = h["is_dir"] if "is_dir" in h else not os.path.splitext(h["item"])[1]
        return file_kind(h["item"], is_dir)

    def _hist_scope_match(self, h):
        scope = self.hist_scope.get()
        if scope == "failed":
            return not h.get("ok", True)
        if scope in ("to_phone", "to_mac"):
            return self._hist_side_key(h) == ("phone" if scope == "to_phone" else "mac")
        return True

    def _show_history(self):
        tree = self.hist_tree
        keep = self._selected_history()
        tree.delete(*tree.get_children())
        term = self.hist_filter.text.lower()
        self.hist_rows = {}
        n = 0
        days = {}
        today = dt.date.today()
        for h in self.history:
            if not self._hist_scope_match(h):
                continue
            if term and not any(term in str(h.get(k, "")).lower() for k in ("item", "from", "to", "direction", "result")):
                continue
            try:
                when = dt.datetime.strptime(h["time"], "%Y-%m-%d %H:%M:%S")
            except (ValueError, KeyError):
                when = None
            day = when.date() if when else None
            if day not in days:
                if day == today:
                    title = "Today"
                elif day == today - dt.timedelta(days=1):
                    title = "Yesterday"
                elif day is None:
                    title = "Earlier"
                else:
                    title = day.strftime("%A, %d %B %Y") if day.year != today.year else day.strftime("%A, %d %B")
                days[day] = [tree.insert("", "end", text="  " + title, open=True, tags=("day",)), title, 0]
            parent = days[day]
            parent[2] += 1
            status, tone = self._hist_status(h)
            mark = {"ok": "✓", "skip": "–", "fail": "✕"}[tone]
            kind = self._hist_kind(h)
            icon = kit.file_icon(kind, 20)
            values = (f"{mark}  {status}", h.get("direction", ""), fmt_size(h["size"]) if h.get("size") else "—",
                      short_path(h.get("to", ""), 2), when.strftime("%H:%M") if when else "")
            opts = {"image": icon} if icon is not None else {}
            iid = tree.insert(parent[0], "end", text="  " + h["item"], values=values,
                              tags=() if tone == "ok" else (tone,), **opts)
            self.hist_rows[iid] = h
            n += 1
            if h is keep:
                tree.selection_set(iid)
                tree.see(iid)
        for parent_id, title, count in days.values():
            tree.item(parent_id, text=f"  {title}  ·  {count} {'transfer' if count == 1 else 'transfers'}")
        if n:
            self.hist_empty.place_forget()
        else:
            if self.history:
                self.hist_empty.set("search", "No matching transfers", "Try another word or show all transfers.")
            else:
                self.hist_empty.set("clock", "No transfers yet", "Everything you copy appears here, newest first.")
            self.hist_empty.place(relx=0.5, rely=0.45, anchor="center")
        total = len(self.history)
        self.hist_count.configure(text=(f"Showing {n} of {total} transfers" if n != total else
                                        f"{total} {'transfer' if total == 1 else 'transfers'}")
                                  + f"   ·   History keeps the latest {core.HISTORY_LIMIT}   ·   "
                                    "Double-click a transfer to open its folder")
        self._update_history_stats()
        self._show_history_detail()
        # one-line summary shown in the main window
        if self.history:
            h = self.history[0]
            ok = h.get("ok", True)
            more = f"  ·  {len(self.history)} in total" if len(self.history) > 1 else ""
            self.hist_summary.configure(
                text=f"Latest: {h['item']}  ·  {h['direction']}  ·  {'Done' if ok else 'Failed'}{more}",
                fg=C["muted"] if ok else C["danger"])
        else:
            self.hist_summary.configure(text="No transfers yet", fg=C["muted"])

    def _update_history_stats(self):
        hist = self.history
        ok = [h for h in hist if h.get("ok", True) and not (h.get("result") or "").startswith("↷")]
        failed = [h for h in hist if not h.get("ok", True)]
        done = len(ok) + len(failed)
        st = self.hist_stats
        st["count"].set(f"{len(hist):,}")
        st["bytes"].set(fmt_size(sum(h.get("size") or 0 for h in ok)) if ok else "0 B")
        st["rate"].set(f"{100 * len(ok) / done:.0f}%" if done else "—",
                       colour=C["success"] if done and not failed else None)
        st["failed"].set(f"{len(failed):,}", colour=C["danger"] if failed else None)

    def _show_history_detail(self):
        h = self._selected_history()
        if not h:
            self.hd_box.place_forget()
            self.hd_none.place(relx=0.5, rely=0.4, anchor="center")
            return
        self.hd_none.place_forget()
        self.hd_box.place(x=22, y=22, width=286)
        key = self._hist_side_key(h)
        icon = kit.file_icon(self._hist_kind(h), 40)
        if icon is not None:
            self.hd_icon.configure(image=icon)
            self.hd_icon.image = icon
        self.hd_name.configure(text=h["item"])
        status, tone = self._hist_status(h)
        soft, tint = {"ok": ("success_soft", "success"), "skip": ("hover", "muted"),
                      "fail": ("danger_soft", "danger")}[tone]
        self.hd_pill.configure(text={"ok": "✓  ", "skip": "–  ", "fail": "✕  "}[tone] + status,
                               bg=C[soft], fg=C[tint])
        try:
            when = dt.datetime.strptime(h["time"], "%Y-%m-%d %H:%M:%S").strftime("%A, %d %B %Y  ·  %H:%M")
        except (ValueError, KeyError):
            when = h.get("time", "")
        detail = (h.get("result") or "").lstrip("✓✕↷ ").strip()
        values = {"direction": h.get("direction", ""), "size": fmt_size(h["size"]) if h.get("size") else "—",
                  "when": when, "from": h.get("from", ""), "to": h.get("to", ""),
                  "detail": detail if tone == "fail" else ""}
        for k, (row, value) in self.hd_fields.items():
            value.configure(text=values[k] or "—")
            if k == "detail":                        # only failed copies have a reason; it is the last row
                if values[k]:
                    row.pack(fill="x", pady=(0, 9))
                else:
                    row.pack_forget()
        can_find = tone != "fail" and not (key == "phone" and not self.sides["phone"].ready())
        self.hd_locate.configure(state="normal" if can_find else "disabled")
        self.hd_finder.configure(visible=key == "mac", state="normal" if tone != "fail" else "disabled")

    def export_history(self):
        if not self.history:
            return self.set_status("History is empty, so there is nothing to export.", error=True)
        from tkinter import filedialog
        import csv
        path = filedialog.asksaveasfilename(
            parent=self.hist_win, title="Export transfer history", defaultextension=".csv",
            initialdir=str(Path.home() / "Desktop"),
            initialfile=f"Phone Copy history {dt.date.today():%Y-%m-%d}.csv",
            filetypes=[("CSV spreadsheet", "*.csv")])
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                cell = csv_cell
                w.writerow(["Date", "Time", "Name", "Result", "Direction", "Size (bytes)", "From", "To", "Details"])
                for h in self.history:
                    date, _, clock = (h.get("time") or "").partition(" ")
                    status, tone = self._hist_status(h)
                    w.writerow([cell(date), cell(clock), cell(h["item"]), status, cell(h.get("direction", "")),
                                h.get("size") or "", cell(h.get("from", "")), cell(h.get("to", "")),
                                cell((h.get("result") or "").lstrip("✓✕↷ ")) if tone == "fail" else ""])
        except OSError as exc:
            return messagebox.showerror("Could not export", str(exc), parent=self.hist_win)
        self.set_status(f"Exported {len(self.history)} transfers to {short_path(path, 2)}.")

    def toggle_history(self):
        win = self.hist_win
        if win.state() == "withdrawn":
            win.deiconify()
            win.lift()
            win.focus_force()
        else:
            win.withdraw()

    def _record(self, direction, src_key, dst_key, results, src_dir, dest_dir):
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for r in results:
            if r.get("skipped"):
                text = "↷ Skipped (already there)"
            elif r["ok"] and r.get("replaced"):
                text = "✓ Replaced"
            elif r["ok"] and r["saved_as"] != r["name"]:
                text = "✓ Kept both"
            elif r["ok"]:
                text = "✓ Done"
            else:
                text = f"✕ {r['detail'] or 'Failed'}"
            self.history.insert(0, {
                "time": now, "direction": direction, "src_side": src_key, "dst_side": dst_key,
                "item": r["saved_as"], "from": src_dir, "to": dest_dir, "ok": r["ok"], "size": r.get("bytes"),
                "is_dir": bool(r.get("is_dir")),
                "result": text,
            })
        del self.history[core.HISTORY_LIMIT:]
        save_json(core.HISTORY_FILE, self.history)
        self._show_history()
        failed = [r for r in results if not r["ok"]]
        skipped = sum(1 for r in results if r.get("skipped"))
        replaced = sum(1 for r in results if r.get("replaced"))
        done = len(results) - len(failed) - skipped
        extras = "".join((f", replaced {replaced}" if replaced else "", f", skipped {skipped}" if skipped else ""))
        if failed:
            self.set_status(f"Copied {done} of {len(results) - skipped}. {len(failed)} not copied{extras}.", error=True)
            real = [r for r in failed if r["detail"] != "Cancelled"]
            if real:
                lost = all(r["detail"] == core.CONNECTION_LOST for r in real)
                n = len(real)
                if lost:
                    head = "The connection to the phone was lost"
                    body = (f"{n} {'item was' if n == 1 else 'items were'} not copied, and the phone didn't come back "
                            "in time. Reconnect the phone and copy again.")
                else:
                    head = f"{n} {'item was' if n == 1 else 'items were'} not copied"
                    body = ""
                lines = [f"{r['name']}" + ("" if lost else f" — {r['detail']}") for r in real[:6]]
                if n > 6:
                    lines.append(f"…and {n - 6} more")
                detail = (body + "\n\n" if body else "") + "\n".join(lines)
                messagebox.showwarning(head, head, detail=detail, parent=self.root)
        elif done == 0 and skipped:
            self.set_status(f"Nothing copied: {skipped} {'item was' if skipped == 1 else 'items were'} already there.")
        else:
            self.set_status(f"Copied {done} item{'s' if done != 1 else ''} ({direction}){extras}.")

    @staticmethod
    def _hist_time(text):
        try:
            return dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").strftime("%d %b  %H:%M")
        except ValueError:
            return text

    @staticmethod
    def _hist_side_key(h):
        # Older entries only have a direction such as "To phone"
        return h.get("dst_side") or ("phone" if h["direction"].lower().endswith("phone") else "mac")

    def locate_history(self):
        sel = self.hist_tree.selection()
        h = self.hist_rows.get(sel[0]) if sel else None
        if not h:
            return
        key = self._hist_side_key(h)
        if key == "phone" and not self.sides["phone"].ready():
            return self.set_status("Connect the phone to locate this file.", error=True)
        self.main.set_side(key, path=h["to"], select=[h["item"]])

    def _history_menu(self, e):
        row = self.hist_tree.identify_row(e.y)
        if not row or row not in self.hist_rows:
            return "break"
        self.hist_tree.selection_set(row)
        h = self.hist_rows[row]
        key = self._hist_side_key(h)
        full = self.sides[key].join(h["to"], h["item"])
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="Show in Phone Copy", command=self.locate_history)
        if key == "mac":
            m.add_command(label="Show in Finder", command=lambda: subprocess.Popen(["open", "-R", full]))
        m.add_command(label="Copy Path", command=lambda: self.copy_path(full))
        m.add_separator()
        m.add_command(label="Remove from History", command=lambda: self._remove_history(h))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()
        return "break"

    def _remove_history(self, h):
        self.history = [x for x in self.history if x is not h]
        save_json(core.HISTORY_FILE, self.history)
        self._show_history()

    def clear_history(self):
        if not self.history:
            return
        if messagebox.askyesno("Clear History", "Remove all entries from History?\nYour files are not affected.",
                               parent=self.root):
            self.history = []
            save_json(core.HISTORY_FILE, self.history)
            self._show_history()
            self.set_status("History cleared.")


def csv_cell(value):
    """A spreadsheet cell that is always shown as text: a file named "=HYPERLINK(…)" or "+cmd…" must not
    become a formula when the exported history is opened in Excel or Numbers."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def check_tools():
    """`Phone Copy --check-tools`: say which adb and ffmpeg the app uses, and that they start."""
    ok = True
    for name, path, args in (("adb", core.ADB, ["version"]), ("ffmpeg", core.FFMPEG, ["-version"]),
                             ("ffprobe", core.FFPROBE, ["-version"]), ("ffplay", core.FFPLAY, ["-version"])):
        try:
            out = subprocess.run([path, *args], capture_output=True, text=True, timeout=20)
            first = (out.stdout or out.stderr).splitlines()[0] if (out.stdout or out.stderr) else ""
            good = out.returncode == 0
        except (OSError, TypeError, subprocess.TimeoutExpired) as exc:
            first, good = str(exc), False
        ok &= good
        print(f"{'OK  ' if good else 'FAIL'} {name:8} {path}  ·  {first}")
    return 0 if ok else 1


def check_network():
    """`Phone Copy --check-network`: say whether macOS lets the app reach the local network."""
    gateway = core.default_gateway()
    blocked = core.local_network_blocked(gateway)
    print(f"router {gateway or 'not found'}  ·  " + ("BLOCKED by Local Network privacy" if blocked else "reachable"))
    return 1 if blocked else 0


def main():
    if "--check-tools" in sys.argv:
        sys.exit(check_tools())
    if "--check-network" in sys.argv:
        sys.exit(check_network())
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
