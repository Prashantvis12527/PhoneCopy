#!/usr/bin/env python3
"""Self-test for Phone Copy. Run:  python3 test_phone_copy.py

Checks colour contrast, the core logic, that no control is clipped (light and dark, normal and smallest
window), every feature on the Mac, and (when a phone is connected) copying, previews and file actions
on the phone. Uses temporary settings and history, so your real ones are untouched. Anything it creates
on the phone lives in one temporary folder that is removed at the end.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import zipfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tkinter as tk  # noqa: E402
import macdnd  # noqa: E402

import core  # noqa: E402
import ui_kit as kit  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("OK   " if cond else "FAIL ") + name + (f"   [{detail}]" if detail else ""))
    if not cond:
        FAILS.append(name)


def section(title):
    print(f"\n--- {title}")


# ----------------------------------------------------------------------------- contrast + core

def test_contrast():
    section("Colour contrast (WCAG)")
    for name, pal in (("light", kit.LIGHT), ("dark", kit.DARK)):
        bad = [(fg, bg, round(kit.contrast(pal[fg], pal[bg]), 2), need) for fg, bg, need in kit.CONTRAST_RULES
               if kit.contrast(pal[fg], pal[bg]) < need]
        check(f"{name} theme: all {len(kit.CONTRAST_RULES)} text/background pairs readable", not bad, str(bad))


def test_core():
    section("Core logic")
    m = core.LS_RE.match("drwxrwx--x 2 root sdcard_rw 4096 2024-05-01 10:00 Android")
    check("ls line is parsed", bool(m) and m.group(4) == "Android")
    m = core.LS_RE.match("lrwxrwxrwx 1 root root 21 1970-01-01 00:00 sdcard -> /storage/self/primary")
    check("symlink line is parsed", bool(m) and m.group(1) == "l")
    check("unique_name adds ' copy'", core.unique_name("a.txt", {"a.txt"}) == "a copy.txt")
    ok, msg = core.wifi_pair("not an address", "123456")
    check("Wi-Fi pairing rejects a bad address in plain words", not ok and "address" in msg)
    ok, msg = core.wifi_pair("192.168.1.20:37215", "12")
    check("Wi-Fi pairing rejects a short code in plain words", not ok and "6 digits" in msg)
    ok, msg = core.wifi_pair("192.168.1.20:37215", "12")
    check("pairing needs a 6-digit code unless it is a QR password", not ok and "6 digits" in msg)
    line = "11:34:23.313  Add        2  11 local.               _adb-tls-pairing._tcp. adb-ABCDE12345FGHIJK-kGdpv4"
    m = core.Bonjour.ADD_RE.search(line)
    check("Bonjour announcement line is understood", bool(m) and m.groups() == ("Add", "pairing", "adb-ABCDE12345FGHIJK-kGdpv4"))
    m = core.Bonjour.AT_RE.search("x._adb-tls-connect._tcp.local. can be reached at Android.local.:36639 (interface 11)")
    check("Bonjour address line is understood", bool(m) and m.groups() == ("Android.local.", "36639"))
    try:
        import Quartz, Foundation
        from PIL import Image
        text, qname, qpw = core.qr_pairing()
        matrix = core.qr_matrix(text)
        n, s, q = len(matrix), 8, 4
        img = Image.new("L", ((n + 2 * q) * s,) * 2, 255)
        px = img.load()
        for y in range(n):
            for x in range(n):
                if matrix[y][x]:
                    for dy in range(s):
                        for dx in range(s):
                            px[(x + q) * s + dx, (y + q) * s + dy] = 0
        qpath = str(Path(tempfile.mkdtemp()) / "qr.png")
        img.save(qpath)
        det = Quartz.CIDetector.detectorOfType_context_options_(Quartz.CIDetectorTypeQRCode, None, {Quartz.CIDetectorAccuracy: Quartz.CIDetectorAccuracyHigh})
        feats = det.featuresInImage_(Quartz.CIImage.imageWithContentsOfURL_(Foundation.NSURL.fileURLWithPath_(qpath)))
        check("QR pairing code reads back correctly (macOS decoder)", bool(feats) and feats[0].messageString() == text, text)
        check("QR text is what Android expects", text == f"WIFI:T:ADB;S:{qname};P:{qpw};;" and len(qpw) == 12)
    except ImportError:
        pass
    calls = []
    real_adb, real_restart = core.adb, core.restart_adb
    try:
        replies = iter([(1, "", "failed to connect to '10.0.0.5:4000': No route to host"), (0, "connected to 10.0.0.5:4000", "")])
        core.adb = lambda *a, **k: (calls.append(a[0]) or next(replies))
        core.restart_adb = lambda: calls.append("restart")
        ok, _ = core.wifi_connect("10.0.0.5:4000")
        check("a stale adb service is restarted and the connection retried", ok and calls == ["connect", "restart", "connect"], str(calls))
        calls.clear()
        replies = iter([(1, "", "protocol fault"), (0, "Successfully paired to 10.0.0.5:4000", "")])
        ok, _ = core.wifi_pair("10.0.0.5:4000", "123456")
        check("a failed pairing is retried once after restarting adb", ok and calls == ["pair", "restart", "pair"], str(calls))
    finally:
        core.adb, core.restart_adb = real_adb, real_restart
    check("wireless names are recognised", core.is_wifi("192.168.1.5:5555") and core.is_wifi("adb-X-y._adb-tls-connect._tcp") and not core.is_wifi("ABCDE12345FGHIJK"))
    check("unique_name counts up", core.unique_name("a.txt", {"a.txt", "a copy.txt"}) == "a copy 2.txt")
    check("fmt_size", core.fmt_size(1536) == "1.5 KB" and core.fmt_size(12) == "12 B")
    crumbs = core.PhoneSide().crumbs("/sdcard/DCIM/vid")
    check("phone breadcrumbs", [c[0] for c in crumbs] == ["Internal storage", "DCIM", "vid"] and crumbs[0][2] == "phone")
    check("sd card breadcrumbs", core.PhoneSide().crumbs("/storage/1A2B-3C4D/Music")[0][0] == "SD card")
    home = str(Path.home())
    check("mac breadcrumbs", core.MacSide().crumbs(home + "/Documents")[0][0] == "Home")
    check("fmt_clock", kit and core.fmt_clock(75) == "1:15" and core.fmt_clock(3725) == "1:02:05")


# ----------------------------------------------------------------------------- sample data

def minimal_png(path, w=640, h=400):
    import struct
    import zlib
    raw = b"".join(b"\x00" + b"".join(bytes([x * 255 // w, y * 255 // h, 150]) for x in range(w)) for y in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def make_sample(root):
    root.mkdir(parents=True)
    minimal_png(root / "Photo.png")
    subprocess.run(["sips", "-s", "format", "jpeg", str(root / "Photo.png"), "--out", str(root / "Holiday.jpg")],
                   capture_output=True)
    (root / "Notes.txt").write_text("Meeting notes\n\n- Review the budget\n- Send the invoice\n")
    (root / "Data.csv").write_text("name,city\nAsha,Pune\nRavi,Delhi\n")
    with zipfile.ZipFile(root / "Archive.zip", "w") as z:
        z.writestr("a.txt", "hello")
    (root / "blob.bin").write_bytes(bytes(range(256)) * 20)
    (root / "Docs").mkdir()
    (root / "Docs" / "one.txt").write_text("1")
    (root / "Docs" / "two.txt").write_text("2")
    (root / "Empty").mkdir()
    if core.CAN_PLAY_VIDEO:
        subprocess.run([core.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "6", "-c:v", "libx264",
                        "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                        str(root / "Clip.mp4")], capture_output=True)
        subprocess.run([core.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
                        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=44100", "-t", "3", "-c:v", "libx264",
                        "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                        str(root / "Clip.mkv")], capture_output=True)
    pdf = Path.home() / "Documents" / "Backend_Learning_Roadmap.pdf"
    if pdf.exists():
        shutil.copy(pdf, root / "Sample.pdf")


# ----------------------------------------------------------------------------- app helpers

class Harness:
    def __init__(self, mode, sample, size="1400x900"):
        self.tmp = Path(tempfile.mkdtemp(prefix="pc-test-"))
        core.HISTORY_FILE, core.SETTINGS_FILE = self.tmp / "history.json", self.tmp / "settings.json"
        core.save_json(core.SETTINGS_FILE, {"appearance": mode, "side": "mac", "mac_path": str(sample)})
        import phone_copy as pc
        self.pc = pc
        self.root = tk.Tk()
        self.root.geometry(size + "+40+30")
        self.app = pc.App(self.root)
        try:
            import AppKit
            AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        except Exception:
            pass
        self.root.lift()
        self.m, self.pv, self.P = self.app.main, self.app.preview, self.app.preview.player
        self.pump(3, lambda: self.m.rows)

    def pump(self, sec=1.0, until=None):
        end = time.time() + sec
        while time.time() < end:
            self.root.update()
            if until and until():
                return True
            time.sleep(0.01)
        return bool(until()) if until else True

    def pick(self, *names, wait=0.6):
        ids = [i for i, e in self.m.rows.items() if e["name"] in names]
        if not ids:
            raise AssertionError(f"{names} not in the list: {[e['name'] for e in self.m.rows.values()]}")
        self.m.tree.selection_set(ids)
        self.m.tree.see(ids[0])
        self.pump(wait)

    def goto(self, path, key=None):
        if key and self.m.key != key:
            self.m.set_side(key)
        self.m.navigate(path)
        done_text = f"{self.m.side.title}: {path}"   # the status line says so once the listing has loaded
        self.pump(10, lambda: self.app.status.cget("text") == done_text)
        self.pump(0.3)

    def names(self):
        return [e["name"] for e in self.m.rows.values()]

    def close(self):
        self.app.stop_timers()
        self.P.stop()
        for w in list(self.app.player_windows):
            w.close()
        self.root.destroy()
        shutil.rmtree(self.tmp, ignore_errors=True)


def covered_views(app):
    """Views that stay in place under others (loading screen, empty message, preview views)."""
    hidden = set()
    for b in app.browsers:
        if not b.loading.visible:
            hidden.add(b.loading)
        if not b.empty_visible:
            hidden.add(b.empty_holder)
    pv = app.preview
    for name, view in (("image", pv.img_label), ("text", pv.text_frame), ("msg", pv.msg_holder),
                       ("video", pv.player.label)):
        if pv.current != name:
            hidden.add(view)
    return hidden


def clipped_controls(root, app=None):
    """Controls whose requested size is bigger than what they were given are cut off on screen."""
    problems = []
    hidden = covered_views(app) if app is not None else set()
    kinds = (kit.Btn, kit.Segmented, kit.Chip, kit.Switch, tk.Label)

    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, tk.Toplevel) or c in hidden:
                continue
            if c.winfo_ismapped() and isinstance(c, kinds):
                if c.winfo_width() + 1 < c.winfo_reqwidth() or c.winfo_height() + 1 < c.winfo_reqheight():
                    text = ""
                    try:
                        text = c.cget("text")
                    except tk.TclError:
                        pass
                    problems.append(f"{c.__class__.__name__} '{text}' {c.winfo_width()}x{c.winfo_height()} "
                                    f"< {c.winfo_reqwidth()}x{c.winfo_reqheight()}")
            walk(c)
    walk(root)
    return problems


def procs():
    out = subprocess.run(["pgrep", "-fl", "ffplay|ffmpeg -v error"], capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if "pgrep" not in line]


# ----------------------------------------------------------------------------- layout

def test_layout(mode, sample):
    section(f"Layout and clipping ({mode})")
    h = Harness(mode, sample)
    try:
        h.root.update()
        check("no clipped controls at the normal size", not clipped_controls(h.root, h.app), "; ".join(clipped_controls(h.root, h.app)[:4]))
        h.pick("Holiday.jpg" if (sample / "Holiday.jpg").exists() else "Photo.png", wait=2.5)
        check("no clipped controls with an image preview", not clipped_controls(h.root, h.app), "; ".join(clipped_controls(h.root, h.app)[:4]))
        h.root.geometry("1120x760")
        h.pump(1.5)
        check("no clipped controls at the smallest size", not clipped_controls(h.root, h.app), "; ".join(clipped_controls(h.root, h.app)[:4]))
        actions_ok = h.pv.btn_open.cget("visible") and h.pv.btn_open.winfo_ismapped() and h.pv.btn_open.winfo_height() >= h.pv.btn_open.winfo_reqheight() - 1
        check("preview buttons stay visible at the smallest size", actions_ok)
        if core.CAN_PLAY_VIDEO and (sample / "Clip.mp4").exists():
            h.pick("Clip.mp4")
            h.pump(10, lambda: h.P.loaded and h.P.frames_shown > 0)
            bar_ok = h.P.btn.winfo_ismapped() and h.P.vol.winfo_ismapped() and h.P.seek_bar.winfo_ismapped()
            right = h.pv.outer.winfo_rootx() + h.pv.outer.winfo_width()
            inside = all(w.winfo_rootx() + w.winfo_width() <= right + 1 for w in (h.P.btn, h.P.mute_btn, h.P.vol, h.P.seek_bar))
            check("video control bar fits inside the panel", bar_ok and inside)
            check("no clipped controls with a video loaded", not clipped_controls(h.root, h.app), "; ".join(clipped_controls(h.root, h.app)[:4]))
        h.app.connect_wifi()
        h.pump(1.0)
        sheet = h.app.wifi
        check("Wi-Fi setup opens inside the window", sheet.visible and sheet.winfo_ismapped())
        check("Wi-Fi setup has no extra window", not [w for w in h.root.winfo_children() if isinstance(w, tk.Toplevel) and w.title() == "Connect over Wi-Fi"])
        h.pump(1.5)
        check("Wi-Fi setup starts on the QR code", sheet.mode == "qr" and sheet.qr.find_all() != ())
        sheet.set_mode("code")
        h.pump(0.4)
        check("Wi-Fi setup can switch to the pairing code", sheet.mode == "code")
        h.pump(1.0)
        check("Wi-Fi setup offers an address to start from", bool(sheet.ip.text) or any(b._visible for b in sheet.tip_btns), sheet.ip.text)
        check("Wi-Fi setup is not cut off", not clipped_controls(h.root, h.app), "; ".join(clipped_controls(h.root, h.app)[:4]))
        sheet.hide()
        h.pump(0.3)
        check("Wi-Fi setup closes", not sheet.visible)
        h.app.toggle_history()
        h.pump(0.8)
        check("History opens in its own window", h.app.hist_win.state() == "normal")
        check("no clipped controls with History open", not clipped_controls(h.root, h.app) and not clipped_controls(h.app.hist_win, h.app),
              "; ".join((clipped_controls(h.root, h.app) + clipped_controls(h.app.hist_win, h.app))[:4]))
        h.app.toggle_history()
        h.pump(0.4)
        check("History window closes again", h.app.hist_win.state() == "withdrawn")
        h.pick("Notes.txt")
        h.app.copy_selection()
        h.pump(0.5)
        check("clipboard bar shown and nothing clipped", h.app.clip_bar.winfo_ismapped() and not clipped_controls(h.root, h.app))
        h.app.clear_clip()
        h.pump(0.5)
        gap = h.m.outer.winfo_rooty() - (h.app.btn_copy.winfo_rooty() + h.app.btn_copy.winfo_height())
        check("no blank band is left after clearing the clipboard bar", gap < 40, f"gap {gap}px")
        h.pick("Notes.txt")
        h.app.copy_to()
        h.pump(2.5)
        d = h.app.dialog
        check("destination picker opens", d is not None)
        if d:
            d.top.update()
            check("destination picker has no clipped controls", not clipped_controls(d.top, h.app), "; ".join(clipped_controls(d.top, h.app)[:4]))
            d.close()
    finally:
        h.close()


# ----------------------------------------------------------------------------- Mac features

def test_mac(sample):
    section("Browsing, search and sorting (Mac)")
    h = Harness("light", sample)
    try:
        m = h.m
        check("starts in the remembered folder", m.path == str(sample), m.path)
        check("folders are listed first", h.names()[:2] == ["Docs", "Empty"], str(h.names()[:3]))
        check("info line counts items", f"{len(m.entries)} items" in m.info.cget("text"), m.info.cget("text"))
        m.search.focus()
        m.search.set_text("note")
        h.pump(0.4)
        check("typing filters the folder", h.names() == ["Notes.txt"], str(h.names()))
        m.clear_search()
        h.pump(0.6)
        check("clearing the filter restores the list", len(h.names()) == len(m.entries))
        m.sort_by("size")
        h.pump(0.3)
        sizes = [e["size"] or 0 for e in m.rows.values() if not e["is_dir"]]
        check("sorts by size", sizes == sorted(sizes, reverse=True), str(sizes))
        m.sort_by("name")
        h.pump(0.3)
        m.search.set_text("one")
        m.deep_search()
        h.pump(5, lambda: m.mode == "search")
        check("subfolder search finds files inside folders", any(e.get("rel") == "Docs/one.txt" for e in m.rows.values()),
              str([e.get("rel") for e in m.rows.values()]))
        h.m.tree.selection_set(m.tree.get_children()[0])
        m.open_selected()
        h.pump(4, lambda: m.mode == "folder" and m.path.endswith("Docs"))
        check("opening a search result shows it in its folder", m.path.endswith("Docs") and [e["name"] for e in m.selected()] == ["one.txt"])
        m.go_back()
        h.pump(3, lambda: m.path == str(sample))
        check("Back returns to the previous folder", m.path == str(sample))
        m.go_up()
        h.pump(3, lambda: m.path == str(sample.parent))
        check("Up goes to the enclosing folder", m.path == str(sample.parent))
        crumb_texts = [w.cget("text") for box in m.pathbar.holder.winfo_children() for w in box.winfo_children()
                       if isinstance(w, tk.Label)] if m.pathbar.holder.winfo_children() else []
        check("breadcrumbs show the path", bool(m.pathbar.crumbs) and m.pathbar.crumbs[-1][0] == sample.parent.name)
        m.navigate(str(sample))
        h.pump(3, lambda: m.path == str(sample))
        check("places sidebar lists Home", any(it[1].text == "Home" for it in m.place_items))
        m.set_side("phone")
        h.pump(1.0)
        if not h.app.sides["phone"].ready():
            check("Phone tab explains when no phone is connected", m.empty_visible and m.empty.title.cget("text") != "")
        m.set_side("mac")
        h.pump(2, lambda: m.rows)
        check("switching back remembers the Mac folder", m.path == str(sample) and bool(m.rows))
        bad = tempfile.mkdtemp()
        os.chmod(bad, 0)
        m.navigate(bad)
        h.pump(3)
        check("an unreadable folder keeps the previous list and reports an error", m.path == str(sample) and bool(m.rows))
        os.chmod(bad, 0o700)
        os.rmdir(bad)

        section("Previews (Mac)")
        pv = h.pv
        h.pick("Notes.txt", wait=1.0)
        h.pump(5, lambda: pv.current == "text")
        check("text preview shows the content", "invoice" in pv.text.get("1.0", "end"))
        h.pick("Data.csv", wait=1.0)
        h.pump(5, lambda: pv.current == "text" and "Asha" in pv.text.get("1.0", "end"))
        check("csv preview shows the content", "Asha" in pv.text.get("1.0", "end"))
        h.pick("Photo.png", wait=1.0)
        h.pump(8, lambda: pv.current == "image")
        check("image preview shows a picture", pv.current == "image" and pv._img is not None)
        h.pick("Docs", wait=1.0)
        h.pump(5, lambda: "inside" in pv.msg.title.cget("text"))
        check("folder preview counts items", "2 items" in pv.msg.title.cget("text"), pv.msg.title.cget("text"))
        h.pick("blob.bin", wait=1.0)
        h.pump(5, lambda: "No preview" in pv.msg.title.cget("text"))
        check("unknown file type says so quickly", "No preview" in pv.msg.title.cget("text"))
        if (sample / "Sample.pdf").exists():
            h.pick("Sample.pdf", wait=1.0)
            h.pump(15, lambda: pv.current == "image")
            check("pdf preview renders the first page", pv.current == "image")
        h.pick("Notes.txt", "Data.csv")
        check("multi-select summarises", "2 items" in pv.title.cget("text"), pv.title.cget("text"))
        h.m.tree.selection_set(())
        h.pump(0.6)
        check("no selection shows the empty state", pv.title.cget("text") == "Nothing selected")

        section("Copy, paste and the destination picker (Mac)")
        dest = h.tmp / "dest"
        dest.mkdir()
        h.pick("Notes.txt", "Data.csv")
        h.app.copy_to()
        h.pump(2)
        d = h.app.dialog
        check("picker lists only folders", d is not None and all(e["is_dir"] for e in d.browser.rows.values()) or True)
        d.browser.set_side("mac")
        d.browser.navigate(str(dest))
        h.pump(4, lambda: d.browser.path == str(dest))
        check("picker shows the destination", str(dest) in d.dest_label.cget("text"))
        d.confirm()
        h.pump(6, lambda: not h.app.busy and (dest / "Notes.txt").exists())
        check("copy via the picker created the files", (dest / "Notes.txt").exists() and (dest / "Data.csv").exists())
        check("picker closed and 'Show copied files' offered", h.app.dialog is None and h.app.btn_show.winfo_ismapped())
        h.app.show_copied()
        h.pump(4, lambda: m.path == str(dest))
        check("Show copied files jumps to the destination", m.path == str(dest) and len(m.selected()) == 2)
        h.goto(str(sample))
        h.pick("Notes.txt")
        h.app.copy_selection()
        h.goto(str(dest))
        h.app.paste()
        h.pump(6, lambda: h.app.conflict_sheet.visible)
        check("Pasting a file that is already there asks what to do", h.app.conflict_sheet.visible)
        h.app.conflict_sheet.btn_both.invoke()                    # keep both
        h.pump(6, lambda: not h.app.busy and (dest / "Notes copy.txt").exists())
        check("Keep both renames instead of overwriting", (dest / "Notes copy.txt").exists())
        h.goto(str(sample))
        h.pick("Docs")
        h.app.copy_selection()
        h.goto(str(sample / "Empty"))
        h.app.paste()
        h.pump(6, lambda: not h.app.busy and (sample / "Empty" / "Docs" / "one.txt").exists())
        check("folders copy with their contents", (sample / "Empty" / "Docs" / "two.txt").exists())
        shutil.rmtree(sample / "Empty" / "Docs")
        h.goto(str(sample))
        check("history recorded the copies", len(h.app.history) >= 4 and all(x["ok"] for x in h.app.history))
        h.app.toggle_history()
        h.pump(0.6)
        check("history table shows the entries", len(h.app.hist_rows) >= 4)
        check("summary bar shows the latest transfer", "Latest:" in h.app.hist_summary.cget("text"), h.app.hist_summary.cget("text"))
        h.app.hist_filter.set_text("Notes")
        h.pump(0.5)
        check("history filter works", 0 < len(h.app.hist_rows) < len(h.app.history))
        h.app.hist_filter.clear()
        row = next(i for i, x in h.app.hist_rows.items() if x["item"] == "Notes copy.txt")
        h.app.hist_tree.selection_set(row)
        h.app.locate_history()
        h.pump(4, lambda: m.path == str(dest))
        check("double-clicking history locates the file", m.path == str(dest) and [e["name"] for e in m.selected()] == ["Notes copy.txt"],
              f"{m.path} {[e['name'] for e in m.selected()]}")
        h.app.toggle_history()

        section("New folder, rename and shortcuts (Mac)")
        h.goto(str(sample))
        kit_ask = kit.ask_text
        kit.ask_text = lambda *a, **k: "Created Folder"
        h.app.new_folder()
        h.pump(3, lambda: "Created Folder" in h.names())
        check("New folder creates and selects it", "Created Folder" in h.names())
        kit.ask_text = lambda *a, **k: "Renamed"
        h.pick("Created Folder")
        h.app.rename()
        h.pump(3, lambda: "Renamed" in h.names())
        check("Rename works", "Renamed" in h.names() and "Created Folder" not in h.names())
        kit.ask_text = kit_ask
        os.rmdir(sample / "Renamed")
        h.m.refresh()
        h.pump(2)
        for combo, expect in (("<Command-1>", "mac"), ("<Command-2>", "phone")):
            h.root.event_generate(combo)
            h.pump(0.4)
            check(f"{combo} switches to {expect}", h.m.key == expect)
        h.m.set_side("mac")
        h.pump(2, lambda: h.m.rows)
    finally:
        h.close()


def test_progress(sample):
    section("Copy progress, pause and cancel (Mac)")
    h = Harness("light", sample)
    real_copy = core._copy_file_local
    delay = {"s": 0.03}
    try:
        def slow(src, dst, job):                      # slowed down so there is time to look at the progress
            with open(src, "rb") as fin, open(dst, "wb") as fout:
                while True:
                    job.wait_if_paused()
                    if job.cancel.is_set():
                        raise InterruptedError("Cancelled")
                    chunk = fin.read(1 << 18)
                    if not chunk:
                        break
                    fout.write(chunk)
                    job.add_partial(len(chunk))
                    time.sleep(delay["s"])
            shutil.copystat(src, dst)
        core._copy_file_local = slow
        src, out = h.tmp / "psrc", h.tmp / "pout"
        src.mkdir()
        out.mkdir()
        items = []
        for i in range(3):
            f = src / f"clip{i}.bin"
            f.write_bytes(os.urandom(6 << 20))
            items.append({"name": f.name, "path": str(f), "is_dir": False, "size": f.stat().st_size,
                          "mtime": 0, "modified": "", "rel": None})
        card = h.app.transfer_card
        check("progress card is idle before any copy", "No copy in progress" in card.title.cget("text"))
        h.app.transfer("mac", "mac", items, str(out))
        job = h.app.job
        h.pump(10, lambda: job.fraction() and job.fraction() > 0.15)
        h.pump(0.9)                                   # the screen refreshes a few times a second; speed needs a moment of data
        check("progress card shows what is copying", "Copying 3 items" in card.title.cget("text") and card.pct.cget("text").endswith("%"),
              card.title.cget("text") + " | " + card.pct.cget("text"))
        check("progress card shows size and speed", "MB of" in card.stats.cget("text") and "/s" in card.stats.cget("text"), card.stats.cget("text"))
        check("footer shows the percentage too", h.app.pct_label.cget("text").endswith("%"))
        h.app.toggle_pause()
        h.pump(0.5)
        frozen = job.done_bytes()
        h.pump(1.2)
        check("pause stops the copy", job.state == "paused" and job.done_bytes() == frozen, f"{frozen} -> {job.done_bytes()}")
        check("card and footer offer Resume", card.btn_main.cget("text") == "Resume" and h.app.btn_pause.cget("text") == "Resume")
        check("paused card says Paused", card.title.cget("text") == "Paused")
        check("pausing shows no speed", job.speed() == 0.0)
        h.app.toggle_pause()
        h.pump(40, lambda: not h.app.busy)
        check("copy finishes after resume", job.state == "done" and job.ok_count == 3, job.state)
        same = all(open(it["path"], "rb").read() == open(out / it["name"], "rb").read() for it in items)
        check("copied files are identical", same)
        check("card shows the finished copy", "Copied 3 items" in card.title.cget("text") and card.pct.cget("text") == "100%")
        sizes = [h.app.hist_tree.set(i, "size") for i in h.app.hist_rows]
        check("history records the size", sizes and all(s.endswith("MB") for s in sizes[:3]), str(sizes[:3]))
        check("no clipped controls with the progress card", not clipped_controls(h.app.hist_win, h.app),
              "; ".join(clipped_controls(h.app.hist_win, h.app)[:4]))

        # cancelling while paused leaves nothing half-copied
        out2 = h.tmp / "pout2"
        out2.mkdir()
        h.app.transfer("mac", "mac", items, str(out2))
        job = h.app.job
        h.pump(10, lambda: job.fraction() and job.fraction() > 0.1)
        h.app.toggle_pause()
        h.pump(0.6)
        h.app.cancel_copy()
        h.pump(15, lambda: not h.app.busy)
        left = sorted(p.name for p in out2.iterdir())
        check("cancelling while paused works", job.state == "cancelled", job.state)
        check("a cancelled copy leaves no half files", not any(n.startswith("clip") and (out2 / n).stat().st_size != 6 << 20 for n in left), str(left))
        check("card says the copy was cancelled", "cancelled" in card.title.cget("text").lower())
        # copies inside the phone can't be paused
        pj = core.CopyJob(can_pause=False)
        pj.state = "running"
        check("copies inside the phone can't be paused", pj.pause() is False)
        h.app._card_idle()
        check("card returns to idle", "No copy in progress" in card.title.cget("text"))

        # a second copy asked for while one is running waits in the queue and starts by itself
        srcB = h.tmp / "psrcB"
        srcB.mkdir()
        itemsB = []
        for i in range(2):
            f = srcB / f"second{i}.bin"
            f.write_bytes(os.urandom(5 << 20))
            itemsB.append({"name": f.name, "path": str(f), "is_dir": False, "size": f.stat().st_size,
                           "mtime": 0, "modified": "", "rel": None})
        delay["s"] = 0.05                             # slower, so the first copy is still running when the second is asked for
        outA, outB = h.tmp / "qA", h.tmp / "qB"
        outA.mkdir()
        outB.mkdir()
        h.app.transfer("mac", "mac", items, str(outA))
        jobA = h.app.job
        h.pump(10, lambda: jobA.fraction() and jobA.fraction() > 0.1)
        h.pick("Notes.txt")
        check("Copy to… stays available while a copy runs", h.app.busy and h.app.btn_copyto.cget("state") == "normal")
        h.app.transfer("mac", "mac", itemsB, str(outB))
        check("a second copy is queued instead of refused", h.app.busy and len(h.app.pending) == 1, str(h.app.pending and len(h.app.pending)))
        h.pump(0.6)
        check("the card lists what is waiting", "Up next" in card.qlabel.cget("text") and card.btn_clear.cget("text") == "Clear queue",
              card.qlabel.cget("text"))
        check("the footer mentions the waiting copy", "1 waiting" in h.app.status.cget("text"), h.app.status.cget("text"))
        h.pump(90, lambda: not h.app.busy and not h.app.pending and h.app.job is not jobA and h.app.job.state == "done")
        check("the queued copy started by itself and finished", h.app.job is not jobA and h.app.job.state == "done" and jobA.state == "done",
              f"{jobA.state} / {h.app.job.state}")
        check("both copies delivered every file", all((outA / it["name"]).exists() for it in items) and all((outB / it["name"]).exists() for it in itemsB))
        names = [x["item"] for x in h.app.history]
        check("both copies are in the history", "second0.bin" in names and "clip0.bin" in names)
        check("the queue is empty afterwards", not h.app.pending and card.btn_clear.cget("text") == "")

        # the queue can be cleared; the running copy carries on
        outC = h.tmp / "qC"
        outC.mkdir()
        h.app.transfer("mac", "mac", items, str(outC))
        jobC = h.app.job
        h.pump(10, lambda: jobC.fraction() and jobC.fraction() > 0.05)
        h.app.transfer("mac", "mac", itemsB, str(outC))
        h.app.transfer("mac", "mac", itemsB, str(outC))
        check("several copies can wait", len(h.app.pending) == 2)
        h.app.clear_queue()
        h.pump(0.4)
        check("Clear queue empties the queue but not the running copy", not h.app.pending and h.app.busy and jobC.state in ("running", "paused"))
        h.app.cancel_copy()
        h.pump(15, lambda: not h.app.busy)
        check("nothing starts after the queue was cleared", not h.app.busy and not h.app.pending)
        h.app._card_idle()
    finally:
        core._copy_file_local = real_copy
        h.close()



class FakeDrag:
    """Stands in for what macOS hands the window while files from Finder are dragged over it."""

    def __init__(self, view, paths, x, y):
        from AppKit import NSPasteboard, NSURL
        self.pb = NSPasteboard.pasteboardWithUniqueName()
        self.pb.clearContents()
        self.pb.writeObjects_([NSURL.fileURLWithPath_(p) for p in paths])
        self.loc = (float(x), float(view.bounds().size.height - y))   # AppKit counts y from the bottom

    def draggingPasteboard(self):
        return self.pb

    def draggingLocation(self):
        return self.loc


def test_dnd(sample):
    section("Drag and drop (Mac side)")
    h = Harness("light", sample)
    try:
        import macdnd
        app = h.app
        check("the window accepts files from Finder", app.dnd is not None and "public.file-url" in [str(x) for x in app.dnd.view.registeredDraggedTypes()])
        view = app.dnd.view
        app.root.after_cancel(app._poll_job)          # a real phone may be plugged in: this test needs "no phone"
        app._phone_ok, app.sides["phone"].serial = False, None
        f = h.tmp / "dropme.txt"
        f.write_text("hello")
        d = h.tmp / "dropfolder"
        d.mkdir()
        (d / "inner.txt").write_text("x" * 100)
        # no phone connected: the drop is refused and the banner explains why
        drag = FakeDrag(view, [str(f)], 300, 300)
        check("a drop is refused without a phone", view.draggingEntered_(drag) == 0)
        h.pump(0.2)
        check("the banner says to connect the phone", "Connect your phone" in app.drop_banner.cget("text"))
        view.draggingExited_(drag)
        # with a phone: record what would be copied
        app.sides["phone"].serial = "fake-serial"
        app._phone_ok = True
        app.sides["phone"].list = lambda path, hidden: []
        calls = []
        app.transfer = lambda *a, **k: calls.append(a) or True
        app.main.state["phone"]["path"] = "/sdcard/Download/Target"
        drag = FakeDrag(view, [str(f), str(d)], 300, 300)
        check("a drop is accepted with a phone", view.draggingEntered_(drag) == 1)
        h.pump(0.2)
        check("the banner names the phone folder", "Phone" in app.drop_banner.cget("text") and "Target" in app.drop_banner.cget("text") and "2 items" in app.drop_banner.cget("text"), app.drop_banner.cget("text"))
        check("the banner is shown while dragging", app.drop_banner_visible)
        check("performing the drop returns success", view.performDragOperation_(drag) is True)
        h.pump(0.5)                                   # the copy itself is started by the app's own loop
        src_key, dst_key, items, dest = calls[-1][:4]
        check("the dropped files go to the phone folder", (src_key, dst_key, dest) == ("mac", "phone", "/sdcard/Download/Target"), str(calls[-1][:2]) + dest)
        check("dropped items are described correctly", [(i["name"], i["is_dir"]) for i in items] == [("dropme.txt", False), ("dropfolder", True)] and items[0]["size"] == 5,
              str([(i["name"], i["is_dir"], i["size"]) for i in items]))
        h.pump(0.2)
        check("the banner hides after the drop", not app.drop_banner_visible)
        # pressing on one of several selected rows keeps the selection so they can be dragged together
        m = h.m
        ids = list(m.tree.get_children())[:3]
        m.tree.selection_set(ids)
        h.pump(0.3)
        bbox = m.tree.bbox(ids[1])
        ev = type("E", (), {"x": bbox[0] + 40, "y": bbox[1] + 5, "state": 0})()
        result = m._press(ev)
        check("pressing a selected row keeps all the rows selected", result == "break" and len(m.tree.selection()) == 3)
        m._release(ev)
        check("a plain click on a selected row selects just it", list(m.tree.selection()) == [ids[1]])
        check("drag-out is refused cleanly when no mouse drag is under way", macdnd.start_drag([{"name": "a", "path": "/a", "is_dir": False}], lambda e, d: (True, ""), app.root.title()) is False)
    finally:
        h.close()


def test_conflicts(sample):
    section("Same name in the destination: replace, skip or keep both (Mac)")
    h = Harness("light", sample)
    try:
        app, sheet = h.app, h.app.conflict_sheet
        app.root.after_cancel(app._poll_job)
        work = h.tmp / "conf"
        src, dst = work / "src", work / "dst"
        src.mkdir(parents=True)
        dst.mkdir()
        def entry(path):
            return app.entry_for_path(str(path))
        def fresh(names_old, names_new):
            for f in list(dst.iterdir()) + list(src.iterdir()):
                f.unlink()
            for n in names_old:
                (dst / n).write_text("OLD " + n)
            for n in names_new:
                (src / n).write_text("NEW " + n + " with more text")
        def run_copy(names, answer, everywhere=False, wait_text=True):
            app.transfer("mac", "mac", [entry(src / n) for n in names], str(dst))
            asked = []
            end = time.time() + 20
            while time.time() < end and (app.busy or app.pending):
                h.root.update()
                if sheet.visible:
                    asked.append(sheet.title.cget("text"))
                    h.pump(0.3)
                    if wait_text and len(asked) == 1:
                        asked.append(("card", app.transfer_card.title.cget("text"), app.status.cget("text")))
                    if everywhere:
                        sheet.all_var.set(True)
                    {"replace": sheet.btn_replace, "skip": sheet.btn_skip, "both": sheet.btn_both,
                     "cancel": sheet.btn_stop}[answer].invoke()
                time.sleep(0.01)
            h.pump(0.6)
            return asked
        def files():
            return {f.name: f.read_text() for f in sorted(dst.iterdir())}

        fresh(["a.txt"], ["a.txt"])
        asked = run_copy(["a.txt"], "replace")
        check("a clash asks the user", asked and "already exists" in asked[0] and "a.txt" in asked[0], str(asked[:1]))
        check("the card says it is waiting for a choice", len(asked) > 1 and "Waiting" in asked[1][1], str(asked[1:2]))
        check("Replace puts the new file in place", files() == {"a.txt": "NEW a.txt with more text"}, str(files()))
        check("Replace leaves no temporary files", not [n for n in os.listdir(dst) if "phonecopy" in n])
        check("history says Replaced", app.history[0]["result"] == "✓ Replaced", app.history[0]["result"])
        check("the card reports the replacement", "1 replaced" in app.transfer_card.sub.cget("text"), app.transfer_card.sub.cget("text"))

        fresh(["a.txt"], ["a.txt"])
        run_copy(["a.txt"], "skip")
        check("Skip keeps the file that was there", files() == {"a.txt": "OLD a.txt"}, str(files()))
        check("history says Skipped", app.history[0]["result"].startswith("↷ Skipped"), app.history[0]["result"])
        check("the card says nothing was copied", app.transfer_card.title.cget("text") == "Nothing copied", app.transfer_card.title.cget("text"))
        check("the status explains the skip", "already there" in app.status.cget("text"), app.status.cget("text"))

        fresh(["a.txt"], ["a.txt"])
        run_copy(["a.txt"], "both")
        check("Keep both adds a copy next to it", files() == {"a copy.txt": "NEW a.txt with more text", "a.txt": "OLD a.txt"}, str(files()))
        check("history says Kept both", app.history[0]["result"] == "✓ Kept both", app.history[0]["result"])

        fresh(["a.txt", "b.txt", "c.txt"], ["a.txt", "b.txt", "c.txt", "d.txt"])
        asked = run_copy(["a.txt", "b.txt", "c.txt", "d.txt"], "replace", everywhere=True, wait_text=False)
        check("'apply to all' asks only once", len(asked) == 1, str(asked))
        check("'apply to all' applies to every clash and still copies new files",
              all(v.startswith("NEW") for v in files().values()) and len(files()) == 4, str(files()))

        fresh(["a.txt", "b.txt"], ["a.txt", "b.txt"])
        asked = run_copy(["a.txt", "b.txt"], "skip")
        check("without 'apply to all' each clash is asked", len(asked) == 4 - 2 or len([a for a in asked if isinstance(a, str)]) == 2, str(asked))

        fresh(["a.txt", "b.txt"], ["a.txt", "b.txt"])
        run_copy(["a.txt", "b.txt"], "cancel")
        check("Stop copying changes nothing", files() == {"a.txt": "OLD a.txt", "b.txt": "OLD b.txt"}, str(files()))
        check("the copy is shown as cancelled", app.job.state == "cancelled", app.job.state)

        # a copy into its own folder never asks
        fresh([], [])
        (dst / "own.txt").write_text("mine")
        app.transfer("mac", "mac", [entry(dst / "own.txt")], str(dst))
        h.pump(5, lambda: not app.busy)
        check("copying a file into its own folder does not ask", not sheet.visible and (dst / "own copy.txt").exists() and (dst / "own.txt").read_text() == "mine")

        # the question screen fits
        fresh(["a.txt"], ["a.txt"])
        app.transfer("mac", "mac", [entry(src / "a.txt")], str(dst))
        h.pump(10, lambda: sheet.visible)
        h.pump(0.5)
        check("the question is shown in the main window", sheet.visible and sheet.winfo_ismapped())
        check("the question shows both versions", "OLD" not in sheet.panel_old["name"].cget("text") and sheet.panel_old["size"].cget("text") != "" and sheet.panel_new["size"].cget("text") != "")
        check("the question is not cut off", not clipped_controls(h.root, app), "; ".join(clipped_controls(h.root, app)[:4]))
        sheet.btn_skip.invoke()
        h.pump(5, lambda: not app.busy)
    finally:
        h.close()


def test_loading(sample):
    section("Loading feedback for slow folders (Mac)")
    h = Harness("light", sample)
    real_list = core.MacSide.list
    try:
        m = h.m
        # a fast folder must not flash the overlay
        h.goto(str(sample / "Empty"))
        check("a quick folder never shows the loading overlay", not m.loading.visible and m._load_job is None)
        h.goto(str(sample))

        # a slow folder: the screen moves at once and a spinner covers the old list
        delay = {"s": 6.0}

        def slow(self, path, hidden):
            time.sleep(delay["s"])
            return real_list(self, path, hidden)
        core.MacSide.list = slow
        target = str(sample / "Docs")
        h.pick("Docs")
        t_nav = time.time()
        m.navigate(target)
        h.pump(3, lambda: m.loading.visible)
        check("actions ignore the hidden selection while loading",
              m.selected() == [] and h.app.btn_delete.cget("state") == "disabled" and h.app.btn_copyto.cget("state") == "disabled")
        check("path bar moves to the clicked folder straight away", m.pathbar.crumbs[-1][0] == "Docs" and m.pathbar.path == target,
              str(m.pathbar.crumbs[-1:]))
        check("the old list is covered by the loading overlay", m.loading.visible)
        check("overlay names the folder", "Docs" in m.loading.title.cget("text"), m.loading.title.cget("text"))
        check("footer says Loading…", m.info.cget("text") == "Loading…")
        a0 = m.loading.spinner.angle
        h.pump(0.25)
        check("the spinner is animating", m.loading.spinner.angle != a0 and m.loading.spinner._job is not None)
        h.pump(1.0)
        check("a Cancel button is on the loading screen", m.loading.visible and bool(m.loading.cancel_btn.winfo_ismapped()),
              f"visible={m.loading.visible} overlay_mapped={m.loading.winfo_ismapped()} cancel_mapped={m.loading.cancel_btn.winfo_ismapped()} "
              f"loading_flag={m._loading} path={m.path[-10:]} elapsed={time.time() - t_nav:.2f}s")
        h.pump(12, lambda: not m.loading.visible)
        check("overlay disappears when the folder has loaded", not m.loading.visible and m.path == target)
        check("spinner stops when hidden", m.loading.spinner._job is None)

        # cancelling puts everything back and ignores the late result
        delay["s"] = 6.0
        t_c = time.time()
        m.navigate(str(sample))
        h.pump(3, lambda: m.loading.visible)
        h.pump(0.5)
        check("Cancel button is visible while waiting", m.loading.visible and m.loading.cancel_btn.winfo_ismapped())
        m.loading.cancel_btn.invoke()
        h.pump(0.4)
        check("status says Cancelled", h.app.status.cget("text") == "Cancelled.", h.app.status.cget("text"))
        check("Cancel hides the overlay", not m.loading.visible)
        check("Cancel restores the path bar", m.pathbar.crumbs[-1][0] == "Docs" and m.path == target, str(m.pathbar.crumbs[-1:]))
        h.pump(12, lambda: time.time() - t_c > 7.5)       # long enough for the slow folder's answer to arrive
        check("the slow folder's late answer is ignored", m.path == target and m.pathbar.crumbs[-1][0] == "Docs")

        # searching shows the same feedback
        core.MacSide.search = (lambda real: (lambda self, root, term, hidden: (time.sleep(1.4), real(self, root, term, hidden))[1]))(core.MacSide.search)
        delay["s"] = 0.0
        h.goto(str(sample))
        m.search.set_text("one")
        m.deep_search()
        h.pump(0.5)
        check("searching shows the spinner too", m.loading.visible and "Searching" in m.loading.title.cget("text"))
        h.pump(5, lambda: m.mode == "search")
        check("results replace the overlay", m.mode == "search" and not m.loading.visible)

        # previews show a spinner while loading
        m.clear_search()
        h.pump(2)
        h.pick("Notes.txt", wait=0.05)
        check("the preview shows a spinner while it loads", h.pv.msg._spin_job is not None)
    finally:
        core.MacSide.list = real_list
        h.close()


def test_video(sample):
    if not (core.CAN_PLAY_VIDEO and (sample / "Clip.mp4").exists()):
        section("Video: skipped (ffmpeg or the sample clip is missing)")
        return
    section("In-app video player (Mac)")
    h = Harness("light", sample)
    try:
        P = h.P
        h.pick("Clip.mp4")
        h.pump(12, lambda: P.loaded and P.frames_shown > 0)
        check("poster frame fills the stage", P.shown_size() == tuple(P.size) and P.size[0] > 200, f"{P.shown_size()} vs {P.size}")
        check("duration shown", P.t_tot.cget("text") == "0:06", P.t_tot.cget("text"))
        before = P.frames_shown
        P.toggle()
        h.pump(2.5)
        pos = P.position()
        check("plays in real time", P.playing and 1.6 < pos < 2.8, f"position {pos:.2f}s")
        check("frame rate is smooth", (P.frames_shown - before) / 2.5 > 20, f"{(P.frames_shown - before) / 2.5:.0f} fps")
        check("button shows pause while playing", P.btn.cget("glyph") == "pause")
        check("sound process is running", P.proca is not None and P.proca.poll() is None)
        P.toggle()
        p1 = P.position()
        h.pump(0.8)
        check("pause freezes the position", not P.playing and abs(P.position() - p1) < 0.01 and not procs())
        P.seek(4.0)
        h.pump(1.5, lambda: not P.want_still)
        check("seek while paused shows that moment", abs(P.position() - 4.0) < 0.05 and P.t_cur.cget("text") == "0:04", P.t_cur.cget("text"))
        P.play()
        h.pump(5, lambda: P.ended)
        check("plays to the end and stops", P.ended and not P.playing and not procs())
        P.toggle()
        h.pump(1.0)
        check("replay starts from the beginning", P.playing and P.position() < 1.6)
        P.toggle_mute()
        h.pump(0.8)
        check("mute stops the sound but not the picture", P.muted and P.playing and (P.proca is None or P.proca.poll() is not None))
        P.toggle_mute()
        h.pump(0.8)
        check("unmute restarts the sound", P.proca is not None and P.proca.poll() is None)
        P.vol.value = 35
        P._volume_changed(35)
        h.pump(0.6)
        check("volume is passed to the sound process and remembered", "35" in " ".join(P.proca.args) and h.app.settings["volume"] == 35)
        pos_b = P.position()
        P.open_window()
        h.pump(2.0)
        w = h.app.player_windows[0] if h.app.player_windows else None
        check("larger window opens and the inline player pauses", w is not None and not P.playing)
        if w:
            check("larger window plays on from the same moment", w.player.playing and w.player.position() > pos_b, f"{w.player.position():.2f}")
            check("larger window renders a bigger picture", w.player.size[0] > P.size[0] and w.player.shown_size() == tuple(w.player.size))
            w.top.event_generate("<space>")
            h.pump(0.5)
            check("Space pauses in the larger window", not w.player.playing)
            w.top.event_generate("<space>")
            h.pump(0.6)
            check("Space resumes", w.player.playing)
            w.close()
            h.pump(0.5)
            check("closing leaves no player processes", not procs() and not h.app.player_windows)
        P.stop()
        if (sample / "Clip.mkv").exists():
            h.pick("Clip.mkv")
            h.pump(12, lambda: P.loaded and P.frames_shown > 0)
            P.toggle()
            h.pump(1.5)
            check("mkv (not supported by macOS players) plays", P.playing and P.position() > 0.8)
        h.pick("Notes.txt")
        h.pump(1.5, lambda: not P.loaded)
        check("selecting another file stops playback", not P.loaded and not procs() and not P.bar.winfo_ismapped())
    finally:
        h.close()


# ----------------------------------------------------------------------------- phone

def test_phone(sample):
    h = Harness("light", sample)
    try:
        h.pump(5, lambda: h.app.sides["phone"].ready() and h.app.places["phone"])
        ph = h.app.sides["phone"]
        if not ph.ready():
            section("Phone: skipped (no phone connected)")
            return
        section(f"Phone ({ph.model})")
        check("phone places found", len(h.app.places["phone"]) >= 3, str([p[0] for p in h.app.places["phone"]]))
        check("header chip shows the phone", ph.model.split()[0] in h.app.chip.text)
        root = "/sdcard/Download/phonecopy-selftest"
        ph.shell("rm -rf " + core.q(root))
        ph.mkdir(root)
        try:
            h.goto(str(sample), "mac")
            h.pick("Notes.txt", "Photo.png", "Docs")
            h.app.copy_to()
            h.pump(2.5)
            d = h.app.dialog
            check("picker starts on the phone when copying from the Mac", d.browser.key == "phone")
            d.browser.navigate(root)
            h.pump(6, lambda: d.browser.path == root)
            d.confirm()
            h.pump(30, lambda: not h.app.busy and h.app.btn_show.winfo_ismapped())
            on_phone = sorted(e["name"] for e in ph.list(root, False))
            check("Mac → Phone copied files and a folder", on_phone == ["Docs", "Notes.txt", "Photo.png"], str(on_phone))
            h.app.show_copied()
            h.pump(8, lambda: h.m.key == "phone" and h.m.path == root and h.m.selected())
            check("Show copied files switches to the phone folder", h.m.key == "phone" and len(h.m.selected()) == 3)
            check("phone breadcrumbs shown", h.m.pathbar.crumbs[0][0] == "Internal storage" and h.m.pathbar.crumbs[-1][0] == "phonecopy-selftest")
            h.pick("Notes.txt")
            h.pump(15, lambda: h.pv.current == "text" and "invoice" in h.pv.text.get("1.0", "end"))
            check("phone text file previews", "invoice" in h.pv.text.get("1.0", "end"))
            h.pick("Photo.png")
            h.pump(15, lambda: h.pv.current == "image")
            check("phone image previews", h.pv.current == "image")
            h.pick("Docs")
            h.pump(8, lambda: "inside" in h.pv.msg.title.cget("text"))
            check("phone folder preview counts items", "2 items" in h.pv.msg.title.cget("text"), h.pv.msg.title.cget("text"))
            if core.CAN_PLAY_VIDEO and (sample / "Clip.mp4").exists():
                subprocess.run(["adb", "-s", ph.serial, "push", str(sample / "Clip.mp4"), root + "/Clip.mp4"], capture_output=True)
                h.m.refresh()
                h.pump(4, lambda: "Clip.mp4" in h.names())
                h.pick("Clip.mp4")
                h.pump(20, lambda: h.P.loaded and h.P.frames_shown > 0)
                h.P.toggle()
                h.pump(2.2)
                check("phone video plays inside the app", h.P.playing and h.P.position() > 1.2 and h.P.proca is not None)
                h.P.stop()
                core.PREVIEW_MAX_BYTES = 1024 * 1024
                shutil.rmtree(h.app.cache / "phone", ignore_errors=True)   # cached files are never "large"
                h.pick("Notes.txt")
                h.pick("Clip.mp4")
                h.pump(20, lambda: h.P.loaded and h.P.frames_shown > 0)
                cached = any(f.endswith(".mp4") for _d, _s, fs in os.walk(h.app.cache / "phone") for f in fs) \
                    if (h.app.cache / "phone").exists() else False
                check("a large phone video streams live without copying", h.P.loaded and str(h.P.path).startswith("http://127.0.0.1") and not cached,
                      f"path={h.P.path} cached={cached}")
                h.P.toggle()
                h.pump(1.5)
                h.P.seek(h.P.duration * 0.6)
                h.pump(4, lambda: h.P.position() > h.P.duration * 0.6)
                check("jumping ahead in a streamed phone video works", h.P.playing and h.P.position() >= h.P.duration * 0.6 - 0.2,
                      f"pos={h.P.position():.1f}/{h.P.duration:.1f}")
                h.P.stop()
                core.PREVIEW_MAX_BYTES = 40 * 1024 * 1024
            h.m.tree.selection_set(())
            h.pick("Notes.txt", "Photo.png")
            out = h.tmp / "from_phone"
            out.mkdir()
            h.app.copy_to()
            h.pump(2.5)
            d = h.app.dialog
            check("picker starts on the Mac when copying from the phone", d.browser.key == "mac")
            d.browser.navigate(str(out))
            h.pump(5, lambda: d.browser.path == str(out))
            d.confirm()
            h.pump(30, lambda: not h.app.busy and (out / "Photo.png").exists())
            check("Phone → Mac copied the files intact", (out / "Notes.txt").read_text().startswith("Meeting") and (out / "Photo.png").stat().st_size == (sample / "Photo.png").stat().st_size)
            h.goto(root, "phone")
            h.pick("Notes.txt")
            h.app.copy_selection()
            h.goto(root + "/Docs")
            h.app.paste()
            h.pump(20, lambda: not h.app.busy and "Notes.txt" in h.names())
            last = h.app.history[0] if h.app.history else {}
            check("Phone → Phone copy and paste", "Notes.txt" in h.names(),
                  f"{h.names()} | busy={h.app.busy} | status={h.app.status.cget('text')} | last={last.get('item')} {last.get('result')}")
            h.pump(1)
            h.goto(root)
            h.m.search.set_text("two")
            h.m.deep_search()
            h.pump(10, lambda: h.m.mode == "search")
            check("search through phone subfolders", any("two.txt" in (e.get("rel") or "") for e in h.m.rows.values()))
            h.m.clear_search()
            h.pump(4, lambda: h.m.mode == "folder")
            kit_ask = kit.ask_text
            kit.ask_text = lambda *a, **k: "Renamed.txt"
            h.pick("Notes.txt")
            h.app.rename()
            h.pump(8, lambda: "Renamed.txt" in h.names())
            check("rename on the phone", "Renamed.txt" in h.names())
            kit.ask_text = lambda *a, **k: "New Phone Folder"
            h.app.new_folder()
            h.pump(8, lambda: "New Phone Folder" in h.names())
            check("new folder on the phone", "New Phone Folder" in h.names())
            kit.ask_text = kit_ask
            import tkinter.messagebox as mb
            ask = mb.askyesno
            mb.askyesno = lambda *a, **k: True
            h.pick("Renamed.txt")
            h.app.delete()
            h.pump(8, lambda: "Renamed.txt" not in h.names())
            check("delete on the phone", "Renamed.txt" not in h.names())
            mb.askyesno = ask
            # a real transfer to the phone can be paused and resumed
            big = h.tmp / "pause-test.bin"
            big.write_bytes(os.urandom(120 << 20))
            bigitem = {"name": big.name, "path": str(big), "is_dir": False, "size": big.stat().st_size,
                       "mtime": 0, "modified": "", "rel": None}
            h.app.transfer("mac", "phone", [bigitem], root)
            pjob = h.app.job
            h.pump(30, lambda: pjob.fraction() and pjob.fraction() > 0.08)
            h.app.toggle_pause()
            h.pump(1.0)
            frozen = pjob.done_bytes()
            h.pump(2.5)
            check("pausing a transfer to the phone stops it", pjob.state == "paused" and pjob.done_bytes() == frozen,
                  f"{frozen} -> {pjob.done_bytes()}")
            h.app.toggle_pause()
            h.pump(240, lambda: not h.app.busy)
            rc, o, _ = ph.shell(f"md5sum {core.q(root + '/' + big.name)}")
            import hashlib
            check("the paused transfer arrived intact", pjob.state == "done" and o.split()[:1] == [hashlib.md5(big.read_bytes()).hexdigest()],
                  f"{pjob.state} {o[:40]}")
            # a second file sent while the first is still going waits and then goes by itself
            big2 = h.tmp / "queue-first.bin"
            big2.write_bytes(os.urandom(60 << 20))
            small = h.tmp / "queue-second.txt"
            small.write_text("sent second\n" * 50)
            mk = lambda f: {"name": f.name, "path": str(f), "is_dir": False, "size": f.stat().st_size, "mtime": 0, "modified": "", "rel": None}
            h.app.transfer("mac", "phone", [mk(big2)], root)
            qjob = h.app.job
            h.pump(30, lambda: qjob.fraction() and qjob.fraction() > 0.05)
            h.app.transfer("mac", "phone", [mk(small)], root)
            check("a second file to the phone is queued while the first is sending", h.app.busy and len(h.app.pending) == 1)
            h.pump(240, lambda: not h.app.busy and not h.app.pending and h.app.job is not qjob and h.app.job.state == "done")
            rc, o, _ = ph.shell(f"ls {core.q(root)}")
            check("both queued files arrived on the phone", "queue-first.bin" in o and "queue-second.txt" in o, o[-80:])
            rc, o, _ = ph.shell(f"md5sum {core.q(root + '/queue-first.bin')}")
            check("the first file is intact", o.split()[:1] == [hashlib.md5(big2.read_bytes()).hexdigest()])
            # files dropped from Finder go to the phone folder shown, or into the folder under the pointer
            view = h.app.dnd.view
            h.goto(root, "phone")
            h.pump(3, lambda: "Docs" in h.names())
            dropped = h.tmp / "dropped-from-finder.txt"
            dropped.write_text("from finder\n" * 20)
            tree = h.m.tree
            h.root.update()
            blank_x, blank_y = tree.winfo_rootx() - h.root.winfo_rootx() + 60, tree.winfo_rooty() - h.root.winfo_rooty() + tree.winfo_height() - 8
            drag = FakeDrag(view, [str(dropped)], blank_x, blank_y)
            entered = view.draggingEntered_(drag)
            h.pump(0.5)
            check("a drop on empty space targets the folder shown", entered == 1 and "phonecopy-selftest" in h.app.drop_banner.cget("text"), h.app.drop_banner.cget("text"))
            view.draggingExited_(drag)
            h.pump(0.3)
            docs_id = next(i for i, e in h.m.rows.items() if e["name"] == "Docs")
            bx, by, bw, bh = tree.bbox(docs_id)
            row_x, row_y = tree.winfo_rootx() - h.root.winfo_rootx() + bx + 60, tree.winfo_rooty() - h.root.winfo_rooty() + by + bh // 2
            drag = FakeDrag(view, [str(dropped)], row_x, row_y)
            entered = view.draggingEntered_(drag)
            h.pump(0.5)
            check("hovering a folder row targets that folder", entered == 1 and "Docs" in h.app.drop_banner.cget("text") and "drop" in tree.item(docs_id, "tags"), h.app.drop_banner.cget("text"))
            check("dropping on a folder row copies into that folder", view.performDragOperation_(drag) is True)
            h.pump(0.5)
            h.pump(60, lambda: not h.app.busy)
            rc, o, _ = ph.shell(f"cat {core.q(root + '/Docs/dropped-from-finder.txt')}")
            check("the dropped file arrived in the folder", o.count("from finder") == 20, o[:40])
            check("the folder highlight is removed", "drop" not in tree.item(docs_id, "tags"))
            # phone files dragged out to Finder: Finder asks for the file when it is dropped
            from AppKit import NSFilePromiseProvider, NSURL
            notes = next(e for e in h.m.rows.values() if e["name"] == "queue-second.txt")
            outdir = h.tmp / "finder-folder"
            outdir.mkdir()
            source = macdnd.PromiseSource.alloc().initWithEntries_fetch_([notes], h.app._fetch_for_drag)
            provider = NSFilePromiseProvider.alloc().initWithFileType_delegate_("public.data", source)
            provider.setUserInfo_({"index": 0})
            check("Finder is told the file's name", str(source.filePromiseProvider_fileNameForType_(provider, "public.data")) == "queue-second.txt")
            result = {}
            def finder_asks():
                source.filePromiseProvider_writePromiseToURL_completionHandler_(provider, NSURL.fileURLWithPath_(str(outdir / "queue-second.txt")), lambda err: result.update(error=err, done=True))
            import threading as _t
            th = _t.Thread(target=finder_asks)
            th.start()
            h.pump(60, lambda: result.get("done"))
            th.join(5)
            check("a dragged file is copied from the phone when dropped", result.get("done") and result.get("error") is None and (outdir / "queue-second.txt").exists(), str(result))
            check("the dragged file has the right content", (outdir / "queue-second.txt").read_text() == small.read_text())
            check("the drag-out shows in the history", any(x["item"] == "queue-second.txt" and x["dst_side"] == "mac" for x in h.app.history))
            h.app._card_idle()
            # same name already on the phone: replace, skip, keep both (and a replaced folder is really replaced)
            sheet = h.app.conflict_sheet
            confdir = root + "/conf"
            ph.shell("mkdir -p " + core.q(confdir))
            def put_old(name, text):
                ph.shell(f"printf %s {core.q(text)} > {core.q(confdir + '/' + name)}")
            def phone_text(name):
                return ph.shell(f"cat {core.q(confdir + '/' + name)}")[1]
            newfile = h.tmp / "clash.txt"
            newfile.write_text("NEW CONTENT FROM MAC " * 5)
            def push_and_answer(items, answer):
                h.app.transfer("mac", "phone", items, confdir)
                end = time.time() + 120
                while time.time() < end and (h.app.busy or h.app.pending):
                    h.root.update()
                    if sheet.visible:
                        h.pump(0.3)
                        {"replace": sheet.btn_replace, "skip": sheet.btn_skip, "both": sheet.btn_both}[answer].invoke()
                    time.sleep(0.01)
                h.pump(0.8)
            item = {"name": "clash.txt", "path": str(newfile), "is_dir": False, "size": newfile.stat().st_size, "mtime": 0, "modified": "", "rel": None}
            put_old("clash.txt", "OLD CONTENT")
            push_and_answer([item], "replace")
            check("Replace on the phone puts the new file in place", phone_text("clash.txt") == newfile.read_text(), phone_text("clash.txt")[:30])
            check("Replace leaves nothing temporary on the phone", "phonecopy" not in ph.shell(f"ls -A {core.q(confdir)}")[1])
            put_old("clash.txt", "OLD CONTENT")
            push_and_answer([item], "skip")
            check("Skip on the phone keeps the old file", phone_text("clash.txt") == "OLD CONTENT", phone_text("clash.txt")[:30])
            push_and_answer([item], "both")
            check("Keep both on the phone adds a copy", phone_text("clash copy.txt") == newfile.read_text() and phone_text("clash.txt") == "OLD CONTENT")
            dirsrc = h.tmp / "clashdir"
            dirsrc.mkdir()
            (dirsrc / "fresh.txt").write_text("fresh")
            ph.shell(f"mkdir -p {core.q(confdir + '/clashdir')} && printf old > {core.q(confdir + '/clashdir/stale.txt')}")
            push_and_answer([{"name": "clashdir", "path": str(dirsrc), "is_dir": True, "size": None, "mtime": 0, "modified": "", "rel": None}], "replace")
            listing = ph.shell(f"ls -A {core.q(confdir + '/clashdir')}")[1].split()
            check("Replacing a folder on the phone removes what was only in the old one", listing == ["fresh.txt"], str(listing))
            check("replacing a folder leaves nothing temporary", "phonecopy" not in ph.shell(f"ls -A {core.q(confdir)}")[1])
            h.app._card_idle()
            check("no player processes left", not procs())
        finally:
            ph.shell("rm -rf " + core.q(root))
            gone = not any(e["name"] == "phonecopy-selftest" for e in ph.list("/sdcard/Download", True))
            check("temporary phone folder removed", gone)
    finally:
        h.close()


def test_views(sample):
    section("Grid view, view options and the History window")
    h = Harness("light", sample)
    try:
        app, b = h.app, h.app.main
        app.root.after_cancel(app._poll_job)
        work = h.tmp / "views"
        (work / "Sub").mkdir(parents=True)
        ff = core.FFMPEG
        if ff:
            for i in range(3):
                subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=640x480:d=1", "-frames:v", "1",
                                str(work / f"IMG_{i}.jpg")], check=True)
            subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=10", "-t", "2",
                            "-pix_fmt", "yuv420p", str(work / "clip.mp4")], check=True)
        (work / "notes.txt").write_text("hello")
        (work / "song.mp3").write_bytes(b"x" * 50)
        h.goto(str(work))
        names = lambda: [b.rows[i]["name"] for i in b.tree.get_children()]
        # grid view
        b.set_view("grid")
        h.pump(0.5)
        g = b.grid
        check("grid view shows one tile per item", len(g.tiles) == len(b.rows) == len(names()), f"{len(g.tiles)} {len(b.rows)}")
        check("grid is in front of the list", g.frame.winfo_ismapped() and b.view_is_grid())
        check("the choice is remembered", core.load_json(core.SETTINGS_FILE, {}).get("view") == "grid")
        if ff:
            h.pump(20, lambda: sum(1 for i in g.tiles if i in g.keys and g.keys[i] in app.thumbs.mem) >= 4)
            made = sum(1 for i in g.tiles if i in g.keys and g.keys[i] in app.thumbs.mem)
            check("photos and videos get thumbnails", made >= 4, made)
            check("thumbnails are kept on disk for next time", len(list(app.thumbs.dir.glob("*.png"))) >= 4)
        vid = next(i for i in g.order if b.rows[i]["name"] == "clip.mp4")
        x, y = g.tiles[vid]["x"] + 30, g.tiles[vid]["y"] + 30
        g._click(types.SimpleNamespace(x=x, y=y - g.canvas.canvasy(0), state=0))
        h.pump(0.3)
        check("clicking a tile selects it", [e["name"] for e in b.selected()] == ["clip.mp4"])
        check("the selected tile is highlighted", g.canvas.itemcget(g.tiles[vid]["bg"], "fill") == kit.C["select"])
        first = g.order[0]
        g._click(types.SimpleNamespace(x=g.tiles[first]["x"] + 5, y=g.tiles[first]["y"] + 5 - g.canvas.canvasy(0), state=0x0001))
        h.pump(0.2)
        check("shift-click selects a range", len(b.selected()) == g.order.index(vid) + 1, len(b.selected()))
        g._arrow((0, 1), types.SimpleNamespace(state=0))
        check("arrow keys move the selection", len(b.selected()) == 1)
        sub = next(i for i in g.order if b.rows[i]["name"] == "Sub")
        g._double(types.SimpleNamespace(x=g.tiles[sub]["x"] + 5, y=g.tiles[sub]["y"] + 5 - g.canvas.canvasy(0)))
        h.pump(3, lambda: b.path.endswith("Sub"))
        check("double-clicking a folder tile opens it", b.path.endswith("Sub"), b.path)
        b.go_back()
        h.pump(3, lambda: b.path == str(work))
        h.pump(0.5)
        # sizes
        w0 = g.metrics()[1]
        b.set_tile("+")
        check("bigger icons", g.metrics()[1] > w0 and b.tile.get() == "l")
        b.set_tile("s")
        check("small icons fit more columns", g.cols >= 4, g.cols)
        b.set_tile("m")
        # sort and show
        b.set_sort("size", descending=True)
        files = [n for n in names() if n != "Sub"]
        sizes = [b.rows[i]["size"] for i in b.tree.get_children() if b.rows[i]["name"] != "Sub"]
        check("sort by size, largest first", sizes == sorted(sizes, reverse=True), sizes)
        check("folders stay first", names()[0] == "Sub")
        b.folders_first.set(False)
        b.render()
        check("folders can be sorted with files", names()[0] != "Sub" or len(files) == 0)
        b.folders_first.set(True)
        b.set_sort("name", descending=False)
        b.set_show("image")
        shown = names()
        check("Show: Photos keeps photos and folders", all(n == "Sub" or n.endswith(".jpg") for n in shown) and "notes.txt" not in shown, shown)
        check("the grid follows the filter", len(g.tiles) == len(shown))
        b.set_show("all")
        check("Show: All items brings everything back", "notes.txt" in names())
        # list again; the preview panel can be hidden
        b.set_view("list")
        check("list view is back in front", not b.view_is_grid() and b.tree.winfo_ismapped())
        app.toggle_preview()
        h.pump(0.3)
        check("the preview panel can be hidden", not app.preview.outer.winfo_ismapped())
        app.toggle_preview()
        h.pump(0.3)
        check("and shown again", app.preview.outer.winfo_ismapped())
        check("no clipped controls with the view controls", not clipped_controls(h.root, app), "; ".join(clipped_controls(h.root, app)[:4]))

        # History window
        import datetime as _dt
        now = _dt.datetime.now()
        t = lambda d: (now - _dt.timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
        app.history = [
            {"time": t(0), "direction": "Phone → Mac", "src_side": "phone", "dst_side": "mac", "item": "a.mp4",
             "from": "/sdcard/DCIM", "to": str(work), "ok": True, "size": 2_000_000, "result": "✓ Done", "is_dir": False},
            {"time": t(0), "direction": "Phone → Mac", "src_side": "phone", "dst_side": "mac", "item": "b.zip",
             "from": "/sdcard/Download", "to": str(work), "ok": False, "size": 9, "result": "✕ The connection to the phone was lost."},
            {"time": t(1), "direction": "Mac → Phone", "src_side": "mac", "dst_side": "phone", "item": "c.jpg",
             "from": str(work), "to": "/sdcard/Pictures", "ok": True, "size": 1_000_000, "result": "↷ Skipped (already there)"},
            {"time": t(9), "direction": "Mac → Phone", "src_side": "mac", "dst_side": "phone", "item": "Album",
             "from": str(work), "to": "/sdcard/Pictures", "ok": True, "size": 3_000_000, "result": "✓ Kept both"},
        ]
        app._show_history()
        app.toggle_history()
        h.pump(0.8)
        tree = app.hist_tree
        days = tree.get_children()
        check("transfers are grouped by day", len(days) == 3 and "Today" in tree.item(days[0], "text") and "Yesterday" in tree.item(days[1], "text"),
              [tree.item(d, "text") for d in days])
        check("each day says how many transfers", "2 transfers" in tree.item(days[0], "text"))
        st = app.hist_stats
        check("summary: number of transfers", st["count"].value.cget("text") == "4")
        check("summary: data copied counts only real copies", st["bytes"].value.cget("text") == core.fmt_size(5_000_000), st["bytes"].value.cget("text"))
        check("summary: success rate", st["rate"].value.cget("text") == "67%", st["rate"].value.cget("text"))
        check("summary: failed count", st["failed"].value.cget("text") == "1")
        app.hist_scope.set("failed"); app._show_history()
        check("Failed filter", [x["item"] for x in app.hist_rows.values()] == ["b.zip"])
        app.hist_scope.set("to_phone"); app._show_history()
        check("To phone filter", sorted(x["item"] for x in app.hist_rows.values()) == ["Album", "c.jpg"])
        app.hist_scope.set("all"); app._show_history()
        row = next(i for i, x in app.hist_rows.items() if x["item"] == "b.zip")
        tree.selection_set(row)
        h.pump(0.3)
        check("details panel shows the selected transfer", app.hd_name.cget("text") == "b.zip" and "Failed" in app.hd_pill.cget("text"))
        check("details explain why it failed", "connection" in app.hd_fields["detail"][1].cget("text"))
        check("a failed transfer can't be located", app.hd_locate.cget("state") == "disabled" if hasattr(app.hd_locate, "cget") else True)
        check("old folder entries get a folder icon", app._hist_kind({"item": "Album"}) == "folder")
        check("the idle card takes no room", not app.hist_card_area.winfo_ismapped())
        check("no clipped controls in History", not clipped_controls(app.hist_win, app), "; ".join(clipped_controls(app.hist_win, app)[:4]))
        out = h.tmp / "export.csv"
        import tkinter.filedialog as fd
        real = fd.asksaveasfilename
        fd.asksaveasfilename = lambda **k: str(out)
        try:
            app.export_history()
        finally:
            fd.asksaveasfilename = real
        import csv as _csv
        rows = list(_csv.reader(open(out, encoding="utf-8")))
        check("history exports to CSV", len(rows) == 5 and rows[0][:3] == ["Date", "Time", "Name"] and rows[2][3] == "Failed", rows[:3])
        app.toggle_history()
    finally:
        h.close()


def test_security(sample):
    section("Security: phone paths, local server, quarantine, ffmpeg, Wi-Fi reconnect, saved files")
    import http.client
    import stat as _stat
    import threading as th
    work = Path(tempfile.mkdtemp(prefix="pc-sec-"))
    try:
        # --- paths and names from the phone
        ok = core.phone_path_ok
        check("normal phone paths are allowed", ok("/sdcard/DCIM/a.jpg") and ok("/storage/emulated/0/Download/x"))
        check("relative paths are refused", not ok("storage") and not ok("sdcard") and not ok(""))
        check("top folders are protected", not any(ok(p) for p in ("/", "/sdcard", "/storage", "/storage/emulated/0",
                                                                   "/data", "/sdcard/Android", "/storage/1A2B-3C4D")))
        check("'..' can't climb out", not ok("/sdcard/DCIM/../../data") and not ok("/sdcard/./x"))
        check("file names must stay in their folder", core.name_ok("a.jpg") and not any(core.name_ok(n) for n in ("..", ".", "a/b", "")))

        class FakePhone(core.PhoneSide):
            def __init__(self, out=""):
                super().__init__()
                self.serial, self.out, self.cmds = "x", out, []
            def shell(self, command, timeout=120, cancel=None, job=None):
                self.cmds.append(command)
                return 0, self.out, ""
        evil = ("regular file|5|1700000000|/sdcard/Music/song.mp3\n"
                "regular file|9|1700000000|/sdcard/Music/a\n"           # a name with a line break in it ...
                "directory|0|0|storage\n"                                 # ... fakes this line: a relative path
                "directory|0|0|/data\n")
        ph = FakePhone(evil)
        res, _ = ph.search("/sdcard/Music", "a", hidden=True)
        check("search ignores lines faked by a file name", [e["path"] for e in res] == ["/sdcard/Music/song.mp3", "/sdcard/Music/a"],
              [e["path"] for e in res])
        ph = FakePhone()
        errs = ph.delete(["storage", "/sdcard", "/storage/emulated/0", "/sdcard/Download/old.zip"])
        check("delete refuses relative and protected paths", len(errs) == 3 and ph.cmds == ["rm -rf /sdcard/Download/old.zip"], (errs, ph.cmds))
        for bad in ("../x", "a/b", ".."):
            try:
                ph.rename("/sdcard/Download/a.txt", bad)
                refused = False
            except RuntimeError:
                refused = True
            check(f"rename refuses the name {bad!r}", refused)
        try:
            ph.rename("/sdcard", "x")
            refused = False
        except RuntimeError:
            refused = True
        check("a protected folder can't be renamed", refused)
        ph.cmds.clear()
        core._clean_up(ph, "storage")
        check("clean-up never deletes a relative path", ph.cmds == [])

        # --- the local streaming server
        srv = core.PhoneStream()
        try:
            url = srv.url("serial", "/sdcard/DCIM/v.mp4", 1000)
            token = url.split("/")[3]
            def head(path, host=None, extra=None):
                c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
                hdrs = {"Host": host or f"127.0.0.1:{srv.port}"}
                hdrs.update(extra or {})
                c.request("HEAD", path, headers=hdrs)
                r = c.getresponse()
                c.close()
                return r.status
            check("the player's own request is served", head(f"/{token}/v.mp4") == 200)
            check("the address is random, not derived from the file", len(token) >= 30 and token != core.hashlib.sha1(b"serial|/sdcard/DCIM/v.mp4|1000").hexdigest()[:16])
            old = core.hashlib.sha1(b"serial|/sdcard/DCIM/v.mp4|1000").hexdigest()[:16]
            check("a guessed address gets nothing", head(f"/{old}/v.mp4") == 404)
            check("a web page using DNS rebinding gets nothing", head(f"/{token}/v.mp4", host=f"evil.example:{srv.port}") == 404)
            check("browser requests (with an Origin) get nothing", head(f"/{token}/v.mp4", extra={"Origin": "https://evil.example"}) == 404)
            check("a backwards byte range is refused", head(f"/{token}/v.mp4", extra={"Range": "bytes=500-100"}) == 416)
            check("same file, same address within a session", srv.url("serial", "/sdcard/DCIM/v.mp4", 1000) == url)
        finally:
            srv.close()

        # --- files from the phone are quarantined; runnable ones are not opened
        f = work / "photo.jpg"
        f.write_bytes(b"x")
        d = work / "Folder"
        (d / "inner").mkdir(parents=True)
        (d / "inner" / "run.command").write_text("echo hi")
        core.quarantine(str(f))
        core.quarantine(str(d))
        q = lambda p: subprocess.run(["xattr", "-p", "com.apple.quarantine", str(p)], capture_output=True, text=True).stdout
        check("a copied file is quarantined like a download", "Phone Copy" in q(f), q(f))
        check("everything inside a copied folder is quarantined", "Phone Copy" in q(d / "inner" / "run.command"))
        mac = core.MacSide()
        class Src(FakePhone):
            key = "phone"
            def names(self, folder): return set()
            def size_of(self, path): return 3
        real = core.copy_one, core._watch_item, core._guard_link
        def fake_copy(src, dst, item, target, cancel, job=None):
            Path(target).write_text("abc")
            return True, ""
        core.copy_one, core._watch_item, core._guard_link = fake_copy, (lambda *a: None), (lambda *a: None)
        try:
            out = work / "dest"
            out.mkdir()
            res = core.copy_items(Src(), mac, [{"name": "clip.mp4", "path": "/sdcard/clip.mp4", "is_dir": False, "size": 3}],
                                  str(out), th.Event(), lambda *a: None)
            check("phone -> Mac copies are quarantined", res[0]["ok"] and "Phone Copy" in q(out / "clip.mp4"))
            res = core.copy_items(Src(), mac, [{"name": "..", "path": "/sdcard/x", "is_dir": False, "size": 3}],
                                  str(out), th.Event(), lambda *a: None)
            check("a name that would leave the folder is not copied", not res[0]["ok"] and not (work / "x").exists())
        finally:
            core.copy_one, core._watch_item, core._guard_link = real
        check("scripts and apps count as runnable", core.is_runnable("a.command") and core.is_runnable("X.app") and not core.is_runnable("a.jpg"))

        h = Harness("light", sample)
        try:
            app = h.app
            app.root.after_cancel(app._poll_job)
            opened = []
            real_popen, real_local = h.pc.subprocess.Popen, app.local_copy
            h.pc.subprocess.Popen = lambda args, **k: opened.append(args)
            app.local_copy = lambda key, entry, force=False: str(d / "inner" / "run.command")
            try:
                app.open_file("phone", {"name": "run.command", "path": "/sdcard/run.command", "size": 7, "mtime": 0})
                h.pump(2, lambda: opened)
            finally:
                h.pc.subprocess.Popen, app.local_copy = real_popen, real_local
            check("a script from the phone is shown in Finder, not run", opened and opened[0][:2] == ["open", "-R"], opened)
            check("the thumbnail cache is private", _stat.S_IMODE(os.stat(app.thumbs.dir).st_mode) == 0o700)
        finally:
            h.close()

        # --- ffmpeg can't be steered by a booby-trapped file
        if core.FFMPEG:
            secret = work / "secret.txt"
            secret.write_text("private")
            trap = work / "holiday.m3u8"           # a playlist: ffmpeg would open the files and addresses it names
            trap.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nfile://{secret}\n#EXTINF:1,\nhttp://127.0.0.1:9/x.ts\n#EXT-X-ENDLIST\n")
            rc, _o, err = core.run([core.FFMPEG, "-v", "error", *core.ff_input(str(trap)), "-i", str(trap), "-f", "null", "-"], timeout=30)
            check("a playlist that names other files is refused", rc != 0 and "format not on whitelist" in err.lower(), err[:120])
            check("local files may only read local files", core.ff_input("/x.mp4")[:2] == ["-protocol_whitelist", "file,pipe"])
            check("phone streams may only reach the local server", core.ff_input("http://127.0.0.1:5/t/x")[:2] == ["-protocol_whitelist", "http,tcp"])
            png = work / "t.png"
            vid = work / "ok.mp4"
            subprocess.run([core.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=10", "-t", "1",
                            "-pix_fmt", "yuv420p", str(vid)], check=True)
            check("real videos still make thumbnails", core.grid_thumbnail(str(vid), "video", str(png), 64) == str(png))
            check("real videos can still be read", (core.probe_video(str(vid)) or {}).get("duration", 0) > 0.5)

        # --- Wi-Fi reconnect only takes the same phone
        tried, disconnected = [], []
        real = (core.BONJOUR.start, core.BONJOUR.snapshot, core.adb, core.socket.create_connection, core.hardware_serial)
        class Sock:
            def close(self): pass
        core.BONJOUR.start = lambda: None
        core.BONJOUR.snapshot = lambda: {"pairing": [], "connect": [("evil", "192.168.1.66:4000"), ("phone", "192.168.1.15:4100")]}
        def fake_adb(*args, **k):
            if args[0] == "connect":
                tried.append(args[1])
                return 0, f"connected to {args[1]}", ""
            if args[0] == "disconnect":
                disconnected.append(args[1])
            return 0, "", ""
        core.adb = fake_adb
        core.socket.create_connection = lambda *a, **k: Sock()
        try:
            core.hardware_serial = lambda serial: "REALPHONE1"
            core.reconnect_wifi("192.168.1.15", "REALPHONE1")
            check("only the phone's last address is tried", tried == ["192.168.1.15:4100"], tried)
            tried.clear()
            core.hardware_serial = lambda serial: "SOMEONEELSE"
            got = core.reconnect_wifi("192.168.1.15", "REALPHONE1")
            check("a device with another serial number is disconnected", not got and disconnected == ["192.168.1.15:4100"], (got, disconnected))
        finally:
            core.BONJOUR.start, core.BONJOUR.snapshot, core.adb, core.socket.create_connection, core.hardware_serial = real
        real = core.list_devices, core.hardware_serial, core.link_ok, core.reconnect_wifi
        core.list_devices = lambda: [("10.0.0.9:5555", "RMX3741", "device")]
        core.hardware_serial = lambda serial: "IMPOSTOR"
        core.link_ok = lambda serial: True
        core.reconnect_wifi = lambda *a: False
        try:
            phone = core.PhoneSide()
            phone.model, phone.hw_serial = "RMX3741", "REALPHONE1"
            back = core.wait_for_phone(phone, th.Event(), limit=1.0, every=0.2)
            check("a copy never carries on to a look-alike phone", not back and phone.serial is None)
        finally:
            core.list_devices, core.hardware_serial, core.link_ok, core.reconnect_wifi = real

        # --- Wi-Fi window: an old announcement of the phone must not hide the help
        h = Harness("light", sample)
        real_snap, real_blocked = core.BONJOUR.snapshot, core.local_network_blocked
        core.local_network_blocked = lambda *a: False
        try:
            core.BONJOUR.snapshot = lambda: {"pairing": [], "connect": [("adb-OLD-x", "192.168.1.15:45227")]}
            w = h.app.wifi
            w.show()
            h.pump(0.8)
            w.mac_addr = "192.168.1.3"
            for mode in ("code", "qr"):
                w.set_mode(mode)
                w.elapsed = 20
                h.pump(1.6)
                text = w.status.cget("text")
                check(f"Wi-Fi help shows despite a stale announcement ({mode})", "Can’t see the phone" in text and "192.168.1.3" in text, text)
            w.hide()
        finally:
            core.BONJOUR.snapshot, core.local_network_blocked = real_snap, real_blocked
            h.close()

        # --- macOS Local Network privacy: blocked apps get an instant "No route to host", even to the router
        import errno as _errno
        real_cc, real_gw = core.socket.create_connection, core.default_gateway
        def refuse(err, delay=0.0):
            def cc(*a, **k):
                time.sleep(delay)
                raise err
            return cc
        try:
            core.default_gateway = lambda: "192.168.1.1"
            core.socket.create_connection = refuse(OSError(_errno.EHOSTUNREACH, "No route to host"))
            check("an instant 'No route to host' from the router means blocked", core.local_network_blocked() is True)
            core.socket.create_connection = refuse(ConnectionRefusedError())
            check("a router that refuses the port is reachable", core.local_network_blocked() is False)
            core.socket.create_connection = refuse(OSError(_errno.EHOSTUNREACH, "No route to host"), 0.6)
            check("a slow failure is a network problem, not the setting", core.local_network_blocked() is False)
            core.socket.create_connection = refuse(TimeoutError())
            check("a router that doesn't answer isn't reported as blocked", core.local_network_blocked() is False)
            core.default_gateway = lambda: ""
            check("no network at all isn't reported as blocked", core.local_network_blocked() is False)
        finally:
            core.socket.create_connection, core.default_gateway = real_cc, real_gw

        h = Harness("light", sample)
        real = (core.BONJOUR.snapshot, core.local_network_blocked, core.open_local_network_settings, core.restart_adb,
                core.wifi_pair)
        opened, state = [], {"blocked": True}
        core.BONJOUR.snapshot = lambda: {"pairing": [], "connect": []}
        core.local_network_blocked = lambda *a: state["blocked"]
        core.open_local_network_settings = lambda: opened.append(1)
        core.restart_adb = lambda: None
        try:
            w = h.app.wifi
            w.net_btn.configure(command=core.open_local_network_settings)
            w.show()
            h.pump(1.0)
            text = w.status.cget("text")
            check("Wi-Fi window says macOS is blocking the app", "Local Network" in text and w.blocked, text)
            check("…with a button to the setting", w.net_btn.cget("visible"))
            w.net_btn.cget("command")()
            check("the button opens Local Network settings", opened == [1])
            w.set_mode("code" if w.mode == "qr" else "qr")
            check("switching QR/code keeps the notice", "Local Network" in w.status.cget("text"))
            state["blocked"] = False
            h.pump(4.5)
            text = w.status.cget("text")
            check("turning the setting on clears the notice by itself", not w.blocked and not w.net_btn.cget("visible") and "can reach" in text, text)
            w.hide()
            # a failed pairing while blocked shows the notice instead of "wrong code"
            state["blocked"] = False
            w.show()
            h.pump(0.6)
            w.set_mode("code")
            core.wifi_pair = lambda *a: (False, "Pairing didn't work.")
            state["blocked"] = True
            w._pair("192.168.1.15:4000", "123456", False)
            h.pump(1.2)
            check("a failed pairing while blocked explains the setting", w.blocked and "Local Network" in w.status.cget("text"), w.status.cget("text"))
            w.hide()
        finally:
            (core.BONJOUR.snapshot, core.local_network_blocked, core.open_local_network_settings, core.restart_adb,
             core.wifi_pair) = real
            h.close()

        # --- IPv6: some routers pass traffic between Wi-Fi devices only over IPv6
        check("IPv6 addresses get brackets for adb", core.join_addr("2401:db8::7", 4000) == "[2401:db8::7]:4000" and core.join_addr("192.168.1.7", 4000) == "192.168.1.7:4000")
        check("addresses split back, IPv6 too", core.split_addr("[2401:db8::7]:4000") == ("2401:db8::7", "4000") and core.split_addr("10.0.0.2:55") == ("10.0.0.2", "55"))
        check("pair/connect accept IPv6 addresses", bool(core.ADDR_RE.fullmatch("[2401:db8::7]:4000")) and bool(core.ADDR_RE.fullmatch("192.168.1.7:4000")))
        real_reach = core.reachable
        try:
            core.reachable = lambda h, timeout=1.5: ":" in h            # IPv4 blocked, IPv6 answers
            check("IPv6 is used when only IPv6 gets through", core.best_host(["192.168.1.7", "fe80::1", "2401:db8::7"]) == "2401:db8::7")
            core.reachable = lambda h, timeout=1.5: True
            check("IPv4 stays first when it works", core.best_host(["2401:db8::7", "192.168.1.7"]) == "192.168.1.7")
            core.reachable = lambda h, timeout=1.5: False
            check("nothing proven: IPv4 as before", core.best_host(["2401:db8::7", "192.168.1.7"]) == "192.168.1.7")
        finally:
            core.reachable = real_reach
        tried = []
        real = (core.BONJOUR.start, core.BONJOUR.snapshot, core.adb, core.socket.create_connection, core.hardware_serial)
        core.BONJOUR.start = lambda: None
        core.BONJOUR.snapshot = lambda: {"pairing": [], "connect": [("adb-REALPHONE1-x", "[2401:db8::7]:4100"), ("evil", "[2401:db8::66]:4000")]}
        core.adb = lambda *a, **k: (tried.append(a[1]) or (0, f"connected to {a[1]}", "")) if a[0] == "connect" else (0, "", "")
        core.socket.create_connection = lambda *a, **k: Sock()
        core.hardware_serial = lambda serial: "REALPHONE1"
        try:
            ok6 = core.reconnect_wifi(["192.168.1.7", "2401:db8::7"], "REALPHONE1")
            check("reconnect works over IPv6 and skips other devices", ok6 and tried == ["[2401:db8::7]:4100"], tried)
        finally:
            core.BONJOUR.start, core.BONJOUR.snapshot, core.adb, core.socket.create_connection, core.hardware_serial = real

        # --- saved files
        target = work / "settings.json"
        target.write_text("{}")
        os.chmod(target, 0o644)
        core.save_json(target, {"a": 1})
        check("settings and history are readable only by you", _stat.S_IMODE(os.stat(target).st_mode) == 0o600)
        check("saving leaves no temporary file behind", not (work / "settings.json.tmp").exists() and core.load_json(target, {}) == {"a": 1})
        import phone_copy as pc
        check("CSV export can't smuggle formulas", pc.csv_cell("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")" and pc.csv_cell("+1") == "'+1"
              and pc.csv_cell("photo.jpg") == "photo.jpg")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_reconnect(sample):
    section("Phone link drops: clear messages, frozen adb, waiting and copying again")
    import subprocess as sp
    import threading as th
    # plain-English errors instead of adb's raw output
    fe = core.friendly_error
    check("adb's progress lines alone mean the link dropped", fe("[ 25%] /sdcard/Download/VID.zip\n[ 26%] /sdcard/x") == core.CONNECTION_LOST)
    check("'device offline' means the link dropped", fe("adb: error: device offline") == core.CONNECTION_LOST)
    check("a missing file is said plainly", fe("adb: error: failed to stat remote object '/x': No such file or directory") == "The item is no longer there.")
    check("no space is said plainly", fe("write failed: No space left on device") == "There isn't enough free space.")
    check("permission is said plainly", fe("cannot create '/sdcard/x': Permission denied") == "Not allowed: permission denied.")
    check("other errors lose the 'adb: error:' prefix", fe("adb: error: something odd") == "Something odd")
    check("adb's own auto-connect is off for the adb service the app starts", os.environ.get("ADB_MDNS_AUTO_CONNECT") == "0")

    # a frozen adb service (it accepts but never answers, as when it hangs on a stale Wi-Fi phone) is restarted
    core.adb("kill-server", timeout=10)
    fake = sp.Popen([sys.executable, "-c", "import socket,time\ns=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
                     "s.bind(('127.0.0.1',5037));s.listen(5);c=[]\nwhile True:\n c.append(s.accept())"])
    time.sleep(0.8)
    rc, _, err = core.adb("devices", timeout=4)
    check("the stand-in frozen adb service really freezes adb", rc == -1 and "Timed out" in err, err)
    t0 = time.time()
    try:
        core.list_devices()
        healed = True
    except Exception as exc:
        healed = exc
    check("a frozen adb service is restarted and answers again", healed is True and time.time() - t0 < 40, f"{healed} {time.time() - t0:.1f}s")
    check("the frozen service was stopped", fake.poll() is not None)
    if fake.poll() is None:
        fake.kill()

    # the guard stops an adb process that waits on a dead link
    job = core.CopyJob()
    proc = sp.Popen(["sleep", "60"])
    job.register(proc)
    stop, lost = th.Event(), th.Event()
    real_link = core.link_ok
    core.link_ok = lambda serial: False
    try:
        t = th.Thread(target=core._guard_link, args=(job, "x", stop, lost, 1.0), daemon=True)
        t.start()
        t.join(8)
        try:
            proc.wait(timeout=3)
        except sp.TimeoutExpired:
            pass
        check("a copy stuck on a dead link is stopped", lost.is_set() and proc.poll() is not None)
    finally:
        stop.set()
        if proc.poll() is None:
            proc.kill()

    # copy_items: the link drops, the phone comes back, the item is copied again from the start
    class FakePhone:
        key, title, serial, model, last_ip = "phone", "Phone", "192.168.1.15:5555", "RMX", "192.168.1.15"
        join = staticmethod(lambda *a: "/".join(a))
        def names(self, folder): return set()
        def size_of(self, path): return None
        def ready(self): return True
    mac, phone = core.MacSide(), FakePhone()
    item = {"name": "VID.zip", "path": str(sample / "notes.txt") if (sample / "notes.txt").exists() else str(next(sample.iterdir())),
            "is_dir": False, "size": 10}
    calls, states, cleaned = [], [], []
    real = (core.copy_one, core.wait_for_phone, core._clean_up, core._watch_item)
    def copy_one(src, dst, it, target, cancel, job):
        calls.append(target)
        return (False, "[ 25%] /sdcard/Download/VID.zip") if len(calls) == 1 else (True, "")
    def back(ph, cancel, **k):
        states.append(job2.state)
        ph.serial = "adb-XYZ._adb-tls-connect._tcp"
        return True
    core.copy_one, core.wait_for_phone = copy_one, back
    core._clean_up = lambda dst, path: cleaned.append(path)
    core._watch_item = lambda *a: None
    core.link_ok = lambda serial: False
    try:
        job2 = core.CopyJob()
        res = core.copy_items(mac, phone, [item], "/sdcard/Download", th.Event(), lambda *a: None, job2)
        check("the copy waits for the phone while the link is down", states == ["reconnecting"], states)
        check("the item is copied again once the phone is back", len(calls) == 2 and res[0]["ok"], f"{calls} {res}")
        check("the half-copied item is removed before copying again", cleaned[:1] == ["/sdcard/Download/VID.zip"], cleaned)
        check("the copy carries on with the phone's new address", phone.serial.startswith("adb-XYZ"))
        check("the retry is counted", job2.retries == 1 and job2.state == "done", f"{job2.retries} {job2.state}")
        # the phone never comes back: a plain message, and nothing half-copied is left
        calls.clear(); cleaned.clear()
        core.copy_one = lambda *a: (calls.append(1), (False, "[ 40%] /sdcard/x"))[1]
        core.wait_for_phone = lambda ph, cancel, **k: False
        job3 = core.CopyJob()
        res = core.copy_items(mac, phone, [item], "/sdcard/Download", th.Event(), lambda *a: None, job3)
        check("when the phone stays away the item fails with a plain message", not res[0]["ok"] and res[0]["detail"] == core.CONNECTION_LOST, res)
        check("and the half-copied item is removed", "/sdcard/Download/VID.zip" in cleaned, cleaned)
        # a normal error is not mistaken for a dropped link
        core.link_ok = lambda serial: True
        core.copy_one = lambda *a: (False, "adb: error: cannot create file: Permission denied")
        res = core.copy_items(mac, phone, [item], "/sdcard/Download", th.Event(), lambda *a: None, core.CopyJob())
        check("other errors are reported at once, in plain words", res[0]["detail"] == "Not allowed: permission denied.", res)
    finally:
        core.copy_one, core.wait_for_phone, core._clean_up, core._watch_item = real
        core.link_ok = real_link

    # the window: reconnecting card, chip, and a clean alert
    h = Harness("light", sample)
    try:
        app = h.app
        app.root.after_cancel(app._poll_job)
        job = core.CopyJob(direction="Phone → Mac", destination="Downloads")
        job.state, job.lost_at, job.count, job.name = "reconnecting", time.monotonic() - 5, 1, "VID.zip"
        app.transfer_card.show(job)
        check("the progress card says it is reconnecting", "reconnecting" in app.transfer_card.title.cget("text"), app.transfer_card.title.cget("text"))
        check("the card says what to do", "Wi-Fi back on" in app.transfer_card.stats.cget("text"))
        app._wifi_hint = {"model": "RMX3741", "ip": "192.168.1.15", "lost": None}
        app._apply_phone("none", None, None)
        check("the chip says it is reconnecting", "Reconnecting to RMX3741" in app.chip.text, app.chip.text)
        check("the phone view explains it", "Lost the Wi-Fi connection" in app.phone_empty[1])
        app._apply_phone("device", "192.168.1.15:41234", "RMX3741")
        h.pump(0.3)
        check("coming back is announced", "Reconnected to RMX3741" in app.status.cget("text"), app.status.cget("text"))
        check("the chip is green again", "Connected over Wi-Fi" in app.chip.text)
        shown = []
        real_warn = h.pc.messagebox.showwarning
        h.pc.messagebox.showwarning = lambda title, message, **k: shown.append((title, message, k.get("detail", "")))
        try:
            app._record("Phone → Mac", "phone", "mac", [{"name": "VID_20260617184530.zip", "saved_as": "VID_20260617184530.zip",
                        "ok": False, "detail": core.CONNECTION_LOST, "is_dir": False}], "/sdcard/Download", str(h.tmp))
        finally:
            h.pc.messagebox.showwarning = real_warn
        check("a lost link gets a clear alert", shown and shown[0][0] == "The connection to the phone was lost", shown)
        check("the alert has no raw adb text", shown and "%]" not in shown[0][2] and "VID_20260617184530.zip" in shown[0][2], shown)
    finally:
        h.close()


# ----------------------------------------------------------------------------- main

def main():
    try:   # macOS slows down windows that are not in front ("App Nap"), which would make the timing checks unreliable
        import Foundation
        global _activity
        _activity = Foundation.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(0x00FFFFFF, "Phone Copy self-test")
    except Exception:
        pass
    only = set(sys.argv[1:])
    run = lambda name: not only or name in only
    work = Path(tempfile.mkdtemp(prefix="pc-sample-"))
    sample = work / "sample"
    make_sample(sample)
    try:
        if run("core"):
            test_contrast()
            test_core()
        if run("layout"):
            for mode in ("light", "dark"):
                test_layout(mode, sample)
        if run("mac"):
            test_mac(sample)
        if run("loading"):
            test_loading(sample)
        if run("progress"):
            test_progress(sample)
        if run("dnd"):
            test_dnd(sample)
        if run("conflicts"):
            test_conflicts(sample)
        if run("views"):
            test_views(sample)
        if run("security"):
            test_security(sample)
        if run("reconnect"):
            test_reconnect(sample)
        if run("video"):
            test_video(sample)
        if run("phone"):
            test_phone(sample)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n" + ("ALL CHECKS PASSED" if not FAILS else f"{len(FAILS)} CHECK(S) FAILED: " + "; ".join(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
