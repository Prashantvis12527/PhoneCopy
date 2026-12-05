"""Core logic for Phone Copy: adb access, the Mac and Phone sides, copying and video probing.

No user-interface code lives here, so everything in this file can be tested without a window.
"""
import datetime as dt
import errno
import hashlib
import json
import os
import posixpath
import pty
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import string
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

def bundled_tool(name):
    """The copy of `name` inside the Mac app (Contents/MacOS/tools), or None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    path = os.path.join(os.path.dirname(os.path.realpath(sys.executable)), "tools", name)
    return path if os.path.isfile(path) and os.access(path, os.X_OK) else None


def find_tool(name, prefer_bundled=True):
    """Find a command-line tool: the copy inside the app first, then the system's. Apps opened from Finder
    get a minimal PATH, so the usual install locations (Homebrew, Android Studio's SDK) are searched too.
    PHONECOPY_BUNDLED_ONLY=1 uses only the copies inside the app (for checking a build)."""
    only = os.environ.get("PHONECOPY_BUNDLED_ONLY") == "1"
    if (prefer_bundled or only) and bundled_tool(name):
        return bundled_tool(name)
    if only:
        return None
    found = shutil.which(name)
    if found:
        return found
    home = Path.home()
    for folder in ("/opt/homebrew/bin", "/usr/local/bin", str(home / "Library/Android/sdk/platform-tools"),
                   str(home / "Android/Sdk/platform-tools"), "/opt/homebrew/share/android-commandlinetools/platform-tools"):
        path = os.path.join(folder, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return bundled_tool(name)


# A Mac that already has adb (Homebrew, Android Studio) keeps using its own: two different adb versions on one
# Mac keep stopping each other's background service. Without one, the copy inside the app is used.
ADB = os.environ.get("ADB") or find_tool("adb", prefer_bundled=False) or "adb"
# adb's own "auto-connect" to phones it hears about on the network freezes the whole adb service when the
# announced address is stale (after the phone's Wi-Fi was switched off, say): every adb command then times out.
# The app reconnects by itself instead (see reconnect_wifi), so the adb service it starts has this switched off.
os.environ["ADB_MDNS_AUTO_CONNECT"] = "0"
HISTORY_FILE = Path.home() / ".phone_copy_history.json"
SETTINGS_FILE = Path.home() / ".phone_copy_settings.json"
HISTORY_LIMIT = 1000
SEARCH_LIMIT = 500
PREVIEW_MAX_BYTES = 40 * 1024 * 1024     # larger phone files are not pulled for a preview
PREVIEW_TEXT_BYTES = 64 * 1024
CACHE_LIMIT_BYTES = 400 * 1024 * 1024

DATE_FMT = "%d %b %Y  %H:%M"

# One line of toybox `ls -la` output
STAT_TYPES = {"regular file", "regular empty file", "directory", "symbolic link", "fifo", "socket",
              "character special file", "block special file"}     # what `stat -c %F` prints on Android
LS_RE = re.compile(
    r"^([-dlbcps])[-rwxsStT]{9}[@+.]?\s+\d+\s+\S+\s+\S+\s+"
    r"(?:(\d+)\s+)?"
    r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}|[A-Z][a-z]{2}\s+\d+\s+[\d:]+)\s+(.*)$"
)

# (label, folder, icon name used by the UI)
PHONE_PLACES = [
    ("Internal storage", "/sdcard", "phone"),
    ("Camera", "/sdcard/DCIM/Camera", "camera"),
    ("Screenshots", "/sdcard/DCIM/Screenshots", "screenshot"),
    ("Screenshots", "/sdcard/Pictures/Screenshots", "screenshot"),
    ("Downloads", "/sdcard/Download", "download"),
    ("Documents", "/sdcard/Documents", "doc"),
    ("Pictures", "/sdcard/Pictures", "image"),
    ("Movies", "/sdcard/Movies", "film"),
    ("Music", "/sdcard/Music", "music"),
    ("WhatsApp media", "/sdcard/Android/media/com.whatsapp/WhatsApp/Media", "chat"),
    ("Telegram", "/sdcard/Telegram", "plane"),
    ("Telegram", "/sdcard/Download/Telegram", "plane"),
    ("Bluetooth", "/sdcard/Bluetooth", "bluetooth"),
    ("Bluetooth", "/sdcard/Download/Bluetooth", "bluetooth"),
]


def build_crumbs(path, join, root_label, root_path, root_glyph):
    """Breadcrumb segments for `path`: [(label, full_path, glyph or None), ...], root first."""
    crumbs = [(root_label, root_path, root_glyph)]
    rest = path[len(root_path):].strip("/") if path.startswith(root_path) else ""
    here = root_path
    for part in [p for p in rest.split("/") if p]:
        here = join(here, part)
        crumbs.append((part, here, None))
    return crumbs

CATEGORIES = {
    "image": ("Image", "🖼", {".jpg", ".jpeg", ".png", ".gif", ".heic", ".webp", ".bmp", ".tiff", ".svg"}),
    "video": ("Video", "🎬", {".mp4", ".mov", ".mkv", ".avi", ".3gp", ".webm", ".m4v"}),
    "audio": ("Audio", "🎵", {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".amr"}),
    "doc": ("Document", "📄", {".pdf", ".doc", ".docx", ".rtf", ".odt", ".pages", ".txt", ".md"}),
    "sheet": ("Spreadsheet", "📊", {".xls", ".xlsx", ".numbers", ".ods", ".csv", ".tsv"}),
    "slides": ("Presentation", "📽", {".ppt", ".pptx", ".key", ".odp"}),
    "archive": ("Archive", "🗜", {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz"}),
    "app": ("Package", "📦", {".apk", ".apks", ".xapk", ".dmg", ".pkg"}),
}
TEXT_EXTS = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".css", ".js", ".ts",
             ".py", ".sh", ".log", ".ini", ".cfg", ".conf", ".yaml", ".yml", ".toml", ".srt",
             ".vcf", ".ics", ".java", ".kt", ".c", ".h", ".cpp", ".swift", ".sql", ".tex"}
IMAGE_EXTS = CATEGORIES["image"][2]
KNOWN_BINARY = set().union(*(c[2] for c in CATEGORIES.values()))
QUICKLOOK_EXTS = set().union(*(CATEGORIES[k][2] for k in ("image", "video", "doc", "sheet", "slides")))


# ---------- process helpers ----------

def run(cmd, timeout=None, cancel=None, job=None):
    """Run a command and return (rc, stdout, stderr). Stops early if `cancel` is set.
    With a `job`, the process is registered so the copy can be paused and resumed."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if job is not None:
        job.register(proc)
    start = time.monotonic()
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.2)
                return proc.returncode, out, err
            except subprocess.TimeoutExpired:
                cancelled = cancel is not None and cancel.is_set()
                if cancelled or (timeout and time.monotonic() - start > timeout):
                    proc.kill()
                    out, err = proc.communicate()
                    return -1, out, (err or "") + ("Cancelled" if cancelled else "Timed out")
    finally:
        if job is not None:
            job.unregister(proc)


def adb(*args, serial=None, timeout=900, cancel=None, job=None):
    cmd = [ADB] + (["-s", serial] if serial else []) + list(args)
    return run(cmd, timeout=timeout, cancel=cancel, job=job)


def is_wifi(serial):
    """True when the adb name belongs to a wireless connection."""
    return bool(serial) and (":" in serial or "_adb-tls-connect" in serial)


def list_devices():
    """Every phone adb knows about: [(serial, model, state)]. Restarts a frozen adb service once."""
    if shutil.which(ADB) is None and not os.path.isfile(ADB):
        raise RuntimeError("adb was not found. Install it with:  brew install android-platform-tools")
    rc, out, err = adb("devices", "-l", timeout=10)
    if rc != 0:
        restart_adb()                 # the adb service is stuck or broken; a fresh one answers at once
        for attempt in range(3):      # (a service that is still starting can drop the first question)
            rc, out, err = adb("devices", "-l", timeout=20)
            if rc == 0:
                break
            time.sleep(1)
    if rc != 0:
        detail = [l.strip() for l in (err or out).splitlines() if l.strip()]
        raise RuntimeError("adb isn't responding" + (f": {detail[-1]}" if detail else "."))
    found = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        model = next((p.split(":", 1)[1] for p in parts[2:] if p.startswith("model:")), serial)
        found.append((serial, model.replace("_", " "), state))
    return found


def detect_phone():
    """Return (serial, model, state) of the phone adb sees; state 'device' means ready.

    A phone that is ready wins over one that is not, and a cable wins over Wi-Fi.
    """
    found = list_devices()
    if not found:
        return None, None, None
    found.sort(key=lambda d: (d[2] != "device", is_wifi(d[0])))
    return found[0]


def link_ok(serial):
    """True when the phone behind `serial` really answers (a dead Wi-Fi link can still be listed as ready)."""
    if not serial:
        return False
    rc, out, _ = adb("shell", "echo ok", serial=serial, timeout=6)
    return rc == 0 and out.strip() == "ok"


def friendly_error(text, fallback="Something went wrong."):
    """Turn adb's raw output into one plain sentence. Progress lines like "[ 25%] /sdcard/…" are dropped."""
    text = text or ""
    lines = [l.strip() for l in text.splitlines()
             if l.strip() and not re.match(r"^\[\s*\d+%\]", l.strip())]
    low = text.lower()
    if any(k in low for k in ("no space left", "not enough space")):
        return "There isn't enough free space."
    if any(k in low for k in ("permission denied", "read-only file system", "operation not permitted")):
        return "Not allowed: permission denied."
    if any(k in low for k in ("does not exist", "no such file")):
        return "The item is no longer there."
    if (not lines and text.strip()) or any(k in low for k in (
            "device offline", "no devices", "device not found", "closed", "protocol fault", "connection reset",
            "broken pipe", "timed out", "failed to connect", "no route to host", "device '", "not found")):
        return CONNECTION_LOST
    if not lines:
        return fallback
    line = re.sub(r"^(adb: )?(error: )?", "", lines[-1]).strip()
    return (line[:1].upper() + line[1:]) if line else fallback


CONNECTION_LOST = "The connection to the phone was lost."


ADDR_RE = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[\w.\-]+):\d{2,5}")


def join_addr(host, port):
    """"192.168.1.7:4000", or "[2401:…:7e87]:4000" for an IPv6 address (the form adb understands)."""
    host = str(host).strip("[]")
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def split_addr(addr):
    """(host, port) from "1.2.3.4:5555" or "[v6]:5555"; the host comes back without brackets."""
    host, _, port = str(addr).rpartition(":")
    return host.strip("[]"), port


def reachable(host, timeout=1.5):
    """Can this Mac reach `host` at all? Asks a closed port, so no service on the phone is touched (poking the
    pairing port could end the phone's pairing screen): "refused" means the host answered."""
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((host, 9))
        return True
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    finally:
        s.close()


def best_host(hosts):
    """From one phone's addresses, the one to use. IPv4 unless it can't be reached and an IPv6 one can: some
    home routers pass Wi-Fi traffic between devices only over IPv6. Link-local (fe80::) addresses are skipped."""
    v4 = [h for h in hosts if ":" not in h]
    v6 = [h for h in hosts if ":" in h and not h.lower().startswith("fe80")]
    if not v6:
        return v4[0] if v4 else None
    if v4 and reachable(v4[0]):
        return v4[0]
    for h in v6:
        if reachable(h):
            return h
    return v4[0] if v4 else v6[0]


def hardware_serial(serial):
    """The phone's own serial number (ro.serialno), used to make sure a reconnected phone is the same one."""
    rc, out, _ = adb("shell", "getprop ro.serialno", serial=serial, timeout=8)
    value = out.strip()
    return value if rc == 0 and re.fullmatch(r"[\w.\-]{4,64}", value or "") else ""


def reconnect_wifi(last_ip="", expected_serial=""):  # last_ip: one address or a list of the phone's addresses
    """Try to reach a paired phone over Wi-Fi again. The phone announces its current address on the network
    (the port changes every time Wireless debugging restarts), so the announcements are tried first, those
    from `last_ip` before others. Only addresses that answer are handed to adb, so adb never hangs on a
    stale one. Returns True when a phone was connected.

    Safety on shared networks: only the phone's last address is tried (another device announcing itself
    must not be taken for the phone), and when its serial number is known, a phone that answers with a
    different one is disconnected again at once."""
    BONJOUR.start()
    known = {h.lower() for h in ([last_ip] if isinstance(last_ip, str) else list(last_ip)) if h}
    found = BONJOUR.snapshot()["connect"]
    rc, out, _ = adb("mdns", "services", timeout=6)
    if rc == 0:
        found += [("", a) for a in re.findall(r"_adb-tls-connect\._tcp\.?\s+(\d+\.\d+\.\d+\.\d+:\d+)", out)]
    ordered = []
    for name, addr in found:
        host = split_addr(addr)[0].lower()
        mine = host in known or bool(expected_serial and expected_serial in name)
        if known and not mine:
            continue                  # another device announcing itself is never taken for the phone
        if addr not in ordered:
            ordered.append(addr)
    for addr in ordered:
        ip, port = split_addr(addr)
        try:
            socket.create_connection((ip, int(port)), timeout=1.5).close()
        except OSError:
            continue                  # stale announcement or the phone is not on this network
        rc, out, err = adb("connect", addr, timeout=10)
        text = out + err
        if "connected to" in text and "failed" not in text and "cannot" not in text:
            if expected_serial and hardware_serial(addr) != expected_serial:
                adb("disconnect", addr, timeout=10)      # someone else's device: never use it
                continue
            return True
    return False


def wait_for_phone(phone, cancel, limit=600.0, every=3.0):
    """After the link dropped, wait for the same phone to be ready again (by cable or Wi-Fi), reconnecting
    over Wi-Fi meanwhile. Sets `phone.serial` and returns True when it is back."""
    end = time.monotonic() + limit
    model, last_ip = phone.model, getattr(phone, "last_ips", None) or getattr(phone, "last_ip", "")
    hw = getattr(phone, "hw_serial", "")
    while not cancel.is_set() and time.monotonic() < end:
        try:
            ready = [d for d in list_devices() if d[2] == "device" and (not model or d[1] == model)]
        except RuntimeError:
            ready = []
        ready.sort(key=lambda d: is_wifi(d[0]))
        for serial, _model, _state in ready:
            if hw and hardware_serial(serial) != hw:
                continue                      # same model, but not the same phone
            if link_ok(serial):
                phone.serial = serial
                return True
        if not ready:
            reconnect_wifi(last_ip, hw)
        cancel.wait(every)
    return False


# ---------- small helpers ----------

def q(path):
    return shlex.quote(path)


# Folders on the phone that are never deleted, renamed or replaced, whatever a listing or a file name says.
PROTECTED_PHONE = {"/", "/sdcard", "/storage", "/storage/emulated", "/storage/emulated/0", "/storage/self",
                   "/storage/self/primary", "/mnt", "/mnt/sdcard", "/data", "/system", "/vendor", "/product",
                   "/apex", "/proc", "/sys", "/dev", "/odm", "/cache", "/sdcard/Android",
                   "/storage/emulated/0/Android"}


def phone_path_ok(path):
    """True for an absolute, normal phone path that may be changed: not relative (the phone's shell would
    resolve it from "/"), no "." or ".." parts, and not one of the phone's top folders or an SD card root."""
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path or "\n" in path:
        return False
    parts = [p for p in path.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return False
    norm = "/" + "/".join(parts)
    if norm in PROTECTED_PHONE or re.fullmatch(r"/storage/[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}(/Android)?", norm):
        return False
    return True


def name_ok(name):
    """True for a plain file name that stays inside its folder (no "/", not "." or "..", nothing empty)."""
    return isinstance(name, str) and name not in ("", ".", "..") and "/" not in name and "\0" not in name


def _require_phone_path(path, what):
    if not phone_path_ok(path):
        raise RuntimeError(f"{what} refused: “{path}” is not a safe place to change on the phone.")


# File types that run code when opened. Copies from the phone are quarantined like downloads, and these are
# shown in Finder instead of being opened straight from Phone Copy.
RUNNABLE_EXTS = {".app", ".command", ".sh", ".bash", ".zsh", ".csh", ".tool", ".terminal", ".term", ".pkg",
                 ".mpkg", ".dmg", ".scpt", ".scptd", ".applescript", ".workflow", ".action", ".jar", ".py",
                 ".rb", ".pl", ".php", ".js", ".jxa", ".webloc", ".inetloc", ".fileloc", ".url", ".prefpane",
                 ".kext", ".dylib", ".so", ".bundle", ".plugin", ".osax", ".shortcut", ".service", ".saver",
                 ".qlgenerator", ".mdimporter", ".xpc", ".appex", ".mobileconfig", ".exe", ".bat", ".cmd",
                 ".scr", ".vbs", ".ps1", ".desktop", ".configprofile", ".itermcolors", ".bom"}


def is_runnable(name):
    return os.path.splitext(name)[1].lower() in RUNNABLE_EXTS


def quarantine(path):
    """Mark a file (or a folder and everything in it) as coming from outside this Mac, like Safari and
    AirDrop do, so Gatekeeper checks it before any app or script in it can run."""
    value = f"0083;{int(time.time()):08x};Phone Copy;"
    args = ["xattr", "-w"] + (["-r"] if os.path.isdir(path) and not os.path.islink(path) else [])
    try:
        run(args + ["com.apple.quarantine", value, path], timeout=60)
    except OSError:
        pass


def fmt_size(n):
    if n is None:
        return ""
    if n < 1024:
        return f"{n} B"
    value = n / 1024
    for unit in ("KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
        value /= 1024


def fmt_time(ts):
    return dt.datetime.fromtimestamp(ts).strftime(DATE_FMT) if ts else ""


def phone_time(text):
    try:
        d = dt.datetime.strptime(text, "%Y-%m-%d %H:%M")
        return d.timestamp(), d.strftime(DATE_FMT)
    except ValueError:
        return 0, text


def category_of(name):
    ext = os.path.splitext(name)[1].lower()
    for label, icon, exts in CATEGORIES.values():
        if ext in exts:
            return label, icon
    return None, "\U0001F4C3"


def icon_for(name, is_dir):
    return "\U0001F4C1" if is_dir else category_of(name)[1]


def kind_of(name, is_dir):
    if is_dir:
        return "Folder"
    ext = os.path.splitext(name)[1].lower()
    label, _ = category_of(name)
    if label:
        return f"{ext[1:].upper()} {label.lower()}"
    return f"{ext[1:].upper()} file" if ext else "File"


def make_entry(name, is_dir, size, mtime, modified, path, rel=None):
    return {"name": name, "is_dir": is_dir, "size": None if is_dir else size, "mtime": mtime or 0,
            "modified": modified, "path": path, "rel": rel}


def unique_name(name, taken):
    if name not in taken:
        return name
    stem, ext = os.path.splitext(name)
    n = 1
    while True:
        candidate = f"{stem} copy{'' if n == 1 else f' {n}'}{ext}"
        if candidate not in taken:
            return candidate
        n += 1


def parent_of(path):
    return os.path.dirname(path.rstrip("/")) or "/"


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save_json(path, data):
    """Write JSON so that only this user can read it, and atomically: a crash mid-write never leaves a
    half-written (and then discarded) settings or history file behind."""
    tmp = Path(str(path) + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data, indent=1))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def is_hidden_rel(rel):
    return any(part.startswith(".") for part in rel.split("/"))


def sniff_text(path, limit=PREVIEW_TEXT_BYTES):
    """Return the start of the file as text, or None if it does not look like text."""
    try:
        with open(path, "rb") as f:
            data = f.read(limit)
    except OSError:
        return None
    if not data or b"\x00" in data:
        return None
    text = data.decode("utf-8", errors="replace")
    if text.count("\ufffd") > max(3, len(text) // 20):
        return None
    return text


def make_thumbnail(local, outdir, size):
    """Make a PNG preview image of any file Quick Look understands. Returns a path or None."""
    os.makedirs(outdir, exist_ok=True)
    for name in os.listdir(outdir):
        if name.endswith(".png"):
            return os.path.join(outdir, name)
    ext = os.path.splitext(local)[1].lower()
    if ext in IMAGE_EXTS:
        out = os.path.join(outdir, "thumb.png")
        rc, _, _ = run(["sips", "-s", "format", "png", "-Z", str(size), local, "--out", out], timeout=40)
        if rc == 0 and os.path.exists(out):
            return out
    if ext not in QUICKLOOK_EXTS:
        return None
    run(["qlmanage", "-t", "-s", str(size), "-o", outdir, local], timeout=25)
    out = os.path.join(outdir, os.path.basename(local) + ".png")
    return out if os.path.exists(out) else None


# Formats that make ffmpeg open other files or network addresses named inside the media file (playlists,
# manifests, streaming descriptions). A booby-trapped "video" could otherwise make ffmpeg read local files or
# contact a server. Everything else ffmpeg can read stays allowed.
UNSAFE_FORMATS = {"hls", "dash", "concat", "imf", "webm_dash_manifest", "sdp", "rtsp", "rtp", "sap", "tee"}
_FORMATS = None


def _safe_formats():
    global _FORMATS
    if _FORMATS is None:
        names = []
        if FFMPEG:
            rc, out, _ = run([FFMPEG, "-hide_banner", "-demuxers"], timeout=15)
            for line in out.splitlines():
                m = re.match(r"^\s*D[.E ]*[d ]?\s+(\S+)\s", line)
                if m and m.group(1) != "=":
                    names += [n for n in m.group(1).split(",") if n not in UNSAFE_FORMATS]
        _FORMATS = ",".join(sorted(set(names)))
    return _FORMATS


def ff_input(source):
    """Options that go just before ffmpeg's / ffplay's / ffprobe's input: local files may only read local
    files, a phone stream may only talk to Phone Copy's own local server, and playlist-like formats are off."""
    remote = source.startswith("http://127.0.0.1:")
    opts = ["-protocol_whitelist", "http,tcp" if remote else "file,pipe"]
    formats = _safe_formats()
    if formats:
        opts += ["-format_whitelist", formats]
    return opts


def grid_thumbnail(source, kind, out, size, local=True):
    """Write a small PNG picture of an image or video (a local path or a web address) to `out`,
    at least `size` pixels on its short side. Returns `out`, or None when no picture could be made."""
    tmp = out + ".part.png"
    if FFMPEG:
        scale = f"scale={size}:{size}:force_original_aspect_ratio=increase"
        safe = ff_input(source)
        tries = ([["-ss", "1", *safe, "-i", source], [*safe, "-i", source]] if kind == "video"
                 else [[*safe, "-i", source]])
        for args in tries:
            rc, _, _ = run([FFMPEG, "-v", "error", "-y", *args, "-frames:v", "1", "-vf", scale, "-f", "image2",
                            "-c:v", "png", tmp], timeout=30)
            if rc == 0 and os.path.exists(tmp) and os.path.getsize(tmp):
                os.replace(tmp, out)
                return out
    if local and kind == "image":             # HEIC and other formats ffmpeg can't read: macOS's own tool
        rc, _, _ = run(["sips", "-s", "format", "png", "-Z", str(size * 2), source, "--out", tmp], timeout=40)
        if rc == 0 and os.path.exists(tmp):
            os.replace(tmp, out)
            return out
    if local and kind in ("doc", "sheet", "slides"):  # PDFs, Office files: Quick Look draws the first page
        folder = out + ".ql"
        made = make_thumbnail(source, folder, size * 2)
        if made:
            os.replace(made, out)
            shutil.rmtree(folder, ignore_errors=True)
            return out
        shutil.rmtree(folder, ignore_errors=True)
    try:
        os.remove(tmp)
    except OSError:
        pass
    return None


FFMPEG, FFPROBE, FFPLAY = (find_tool(n) for n in ("ffmpeg", "ffprobe", "ffplay"))
CAN_PLAY_VIDEO = bool(FFMPEG and FFPROBE and FFPLAY)
VIDEO_EXTS = CATEGORIES["video"][2]
AUDIO_LAG = 0.2


def probe_video(path):
    """Return duration, frame rate and audio info for a video, or None if it can't be read."""
    rc, out, _ = run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                      *ff_input(path), path], timeout=40)
    if rc != 0:
        return None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        return None
    try:
        num, den = video.get("avg_frame_rate", "0/1").split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    try:
        duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    except ValueError:
        duration = 0.0
    if duration <= 0:
        return None
    return {"duration": duration, "fps": min(30.0, fps) if 1 <= fps <= 240 else 30.0,
            "has_audio": any(s.get("codec_type") == "audio" for s in streams),
            "width": video.get("width"), "height": video.get("height")}


def fmt_clock(seconds):
    seconds = int(max(0, seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


# ---------- connecting over Wi-Fi ----------

def mac_ip():
    """This Mac's address on the Wi-Fi network, e.g. 192.168.29.14, or ''."""
    for iface in ("en0", "en1", "en2"):
        rc, out, _ = run(["ipconfig", "getifaddr", iface], timeout=4)
        if rc == 0 and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", out.strip()):
            return out.strip()
    return ""


def phone_wifi_ip(serial):
    """The Wi-Fi address of a phone that is already reachable (for example by cable), or ''."""
    if not serial:
        return ""
    rc, out, _ = adb("shell", "ip -f inet addr show wlan0", serial=serial, timeout=8)
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", out or "")
    return m.group(1) if m else ""


def phone_wifi_ips(serial):
    """All Wi-Fi addresses of a reachable phone: IPv4 first, then its global IPv6 ones."""
    if not serial:
        return []
    rc, out, _ = adb("shell", "ip addr show wlan0", serial=serial, timeout=8)
    v4 = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", out or "")
    v6 = [a for a in re.findall(r"inet6 ([0-9a-fA-F:]+)/\d+ scope global", out or "")]
    return v4 + v6


def suggest_ips(serial=None, last=""):
    """Likely phone addresses, best first: [(address, why)]. Saves typing the long number."""
    found = []
    live = phone_wifi_ip(serial) if serial else ""
    if live:
        found.append((live, "this phone"))
    if last and last not in [a for a, _ in found]:
        found.append((last, "used last time"))
    return found[:2]


DNSSD = shutil.which("dns-sd") or "/usr/bin/dns-sd"


class Bonjour:
    """Watches the network for phones that announce Wireless debugging.

    Uses macOS's own Bonjour (the `dns-sd` tool). adb's built-in finder often sees nothing on a Mac,
    while this sees the phone straight away. A pseudo-terminal is used because dns-sd holds its
    output back when it is connected to a plain pipe.
    """

    ADD_RE = re.compile(r"\s(Add|Rmv)\s+\d+\s+\d+\s+\S+\s+_adb-tls-(pairing|connect)\._tcp\.\s+(.+?)\s*$")
    AT_RE = re.compile(r"can be reached at (\S+):(\d+)")

    def __init__(self):
        self.lock = threading.Lock()
        self.found = {"pairing": {}, "connect": {}}   # kind -> {instance name: "ip:port"}
        self.hosts = {}                                # instance name -> every address it resolved to
        self.procs = []
        self.running = False

    # ----- running dns-sd -----

    def _spawn(self, argv):
        master, slave = pty.openpty()
        proc = subprocess.Popen(argv, stdout=slave, stderr=slave, stdin=subprocess.DEVNULL, close_fds=True)
        os.close(slave)
        with self.lock:
            self.procs.append(proc)
        return proc, master

    def _lines(self, proc, master, timeout=None):
        buf, end = "", (time.monotonic() + timeout) if timeout else None
        try:
            while self.running and proc.poll() is None:
                if end and time.monotonic() > end:
                    break
                if not select.select([master], [], [], 0.4)[0]:
                    continue
                try:
                    data = os.read(master, 4096)
                except OSError:
                    break
                if not data:
                    break
                buf += data.decode(errors="ignore").replace("\r", "")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    yield line
        finally:
            try:
                os.close(master)
            except OSError:
                pass

    @staticmethod
    def _kill(proc):
        try:
            proc.kill()
            proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass

    # ----- watching -----

    def start(self):
        if self.running:
            return
        self.running = True
        for kind in ("pairing", "connect"):
            threading.Thread(target=self._browse, args=(kind,), daemon=True).start()

    def stop(self):
        self.running = False
        with self.lock:
            procs, self.procs = self.procs, []
            self.found = {"pairing": {}, "connect": {}}
            self.hosts = {}
        for proc in procs:
            self._kill(proc)

    def _browse(self, kind):
        try:
            proc, master = self._spawn([DNSSD, "-B", f"_adb-tls-{kind}._tcp", "local."])
        except OSError:
            return
        for line in self._lines(proc, master):
            m = self.ADD_RE.search(line)
            if not m:
                continue
            action, _kind, name = m.groups()
            if action == "Add":
                threading.Thread(target=self._resolve, args=(kind, name), daemon=True).start()
            else:
                with self.lock:
                    self.found[kind].pop(name, None)

    def _resolve(self, kind, name):
        """Find the address and port behind one announced name."""
        try:
            proc, master = self._spawn([DNSSD, "-L", name, f"_adb-tls-{kind}._tcp", "local."])
        except OSError:
            return
        try:
            for line in self._lines(proc, master, timeout=10):
                m = self.AT_RE.search(line)
                if not m:
                    continue
                host, port = m.groups()
                for _ in range(6):
                    try:
                        infos = socket.getaddrinfo(host, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
                    except OSError:
                        time.sleep(0.4)
                        continue
                    hosts = list(dict.fromkeys(i[4][0].split("%")[0] for i in infos))
                    ip = best_host(hosts)
                    if ip is None:
                        time.sleep(0.4)
                        continue
                    with self.lock:
                        if self.running:
                            self.found[kind][name] = join_addr(ip, port)
                            self.hosts[name] = hosts
                    break
                break
        finally:
            self._kill(proc)

    def hosts_of(self, name):
        with self.lock:
            return list(self.hosts.get(name, []))

    def snapshot(self):
        """What is announced right now: {'pairing': [(name, 'ip:port')], 'connect': [...]}"""
        with self.lock:
            return {k: sorted(v.items()) for k, v in self.found.items()}


BONJOUR = Bonjour()


def wifi_services():
    """Same as BONJOUR.snapshot(), plus anything adb's own finder knows about (usually nothing)."""
    result = BONJOUR.snapshot()
    rc, out, _ = adb("mdns", "services", timeout=8)
    if rc == 0:
        for line in out.splitlines():
            m = re.search(r"(\S+)\s+_adb-tls-(pairing|connect)\._tcp\.?\s+(\d+\.\d+\.\d+\.\d+:\d+)", line)
            if m and m.group(3) not in [a for _n, a in result[m.group(2)]]:
                result[m.group(2)].append((m.group(1), m.group(3)))
    return result


def restart_adb():
    """Restart adb's background service. A service that has been running for hours can go stale and then
    fail every Wi-Fi connection (often with "No route to host") even though the network is fine, and one
    that is stuck reconnecting to a phone that went away answers nothing at all. A stuck one ignores
    "kill-server", so whatever still holds adb's port afterwards is stopped directly."""
    adb("kill-server", timeout=3)
    end = time.monotonic() + 5
    while time.monotonic() < end:           # stop whatever still holds the port, until it is free
        rc, out, _ = run(["lsof", "-ti", "tcp:5037", "-sTCP:LISTEN"], timeout=5)
        pids = out.split()
        if not pids:
            break
        for pid in pids:
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (ValueError, OSError):
                pass
        time.sleep(0.3)
    for _ in range(2):
        rc, _, _ = adb("start-server", timeout=30)
        if rc == 0:
            break
        time.sleep(1)


def wifi_pair(address, secret, any_secret=False):
    """Pair this Mac with the phone. `secret` is the 6-digit code, or the QR password. Returns (ok, message)."""
    address, secret = address.strip(), secret.strip()
    if not ADDR_RE.fullmatch(address):
        return False, "The address should look like 192.168.1.20:37215 — copy it from the pairing screen on the phone."
    if not any_secret and not re.fullmatch(r"\d{6}", secret):
        return False, "The pairing code is 6 digits. Copy it from the pairing screen on the phone."
    for attempt in (1, 2):
        rc, out, err = adb("pair", address, secret, timeout=30)
        text = (out + " " + err).strip()
        if rc == 0 and "uccessfully" in text:
            return True, "Paired."
        if attempt == 1:
            restart_adb()      # a stale adb service is the usual reason a correct code fails; try once more
    return False, ("Pairing didn't work. The code and address on the phone change every time that screen "
                   "reopens. Tap “Pair device with pairing code” again and use the new ones.")


def wifi_connect(address):
    """Connect to a paired phone. Returns (ok, message)."""
    address = address.strip()
    if not ADDR_RE.fullmatch(address):
        return False, "The address should look like 192.168.1.20:41234."
    text = ""
    for attempt in (1, 2):
        rc, out, err = adb("connect", address, timeout=20)
        text = (out + " " + err).strip()
        if "connected to" in text and "failed" not in text and "cannot" not in text:
            return True, "Connected."
        if attempt == 1 and ("No route to host" in text or "failed to connect" in text):
            restart_adb()
    return False, text or "Could not connect."


LOCAL_NETWORK_SETTINGS = "x-apple.systempreferences:com.apple.preference.security?Privacy_LocalNetwork"
LOCAL_NETWORK_BLOCKED = ("macOS is blocking Phone Copy from your local network, so it can’t reach the phone. "
                         "Turn on Phone Copy in System Settings › Privacy & Security › Local Network, then try again.")


def default_gateway():
    """The Wi-Fi router's IPv4 address, or ""."""
    rc, out, _ = run(["route", "-n", "get", "default"], timeout=5)
    m = re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", out) if rc == 0 else None
    return m.group(1) if m else ""


def local_network_blocked(gateway=None):
    """True when macOS's Local Network privacy setting stops Phone Copy (and the adb it starts) from reaching
    devices on the Wi-Fi. macOS then fails every connection to a local address at once with "No route to
    host", even to the router, which is always there; a device that is really missing takes seconds to fail.
    The first check is also what makes macOS ask the user for permission."""
    if sys.platform != "darwin":
        return False
    host = default_gateway() if gateway is None else gateway
    if not host:
        return False
    start = time.monotonic()
    try:
        with socket.create_connection((host, 80), timeout=2):
            return False
    except OSError as e:
        return e.errno == errno.EHOSTUNREACH and time.monotonic() - start < 0.5


def open_local_network_settings():
    run(["open", LOCAL_NETWORK_SETTINGS], timeout=10)


def wireless_phone():
    """(serial, model) of a phone that is ready over Wi-Fi, or None, even while a cable is also plugged in."""
    rc, out, _ = adb("devices", "-l", timeout=15)
    if rc != 0:
        return None
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device" and is_wifi(parts[0]):
            model = next((p.split(":", 1)[1] for p in parts[2:] if p.startswith("model:")), parts[0])
            return parts[0], model.replace("_", " ")
    return None


def wifi_wait_online(timeout=12.0):
    """Wait until a phone shows up ready over Wi-Fi. Returns (serial, model) or None."""
    end = time.monotonic() + timeout
    while True:
        found = wireless_phone()
        if found:
            return found
        if time.monotonic() >= end:
            return None
        time.sleep(0.6)


def wifi_disconnect():
    adb("disconnect", timeout=15)


# ---------- QR code for pairing ----------

def qr_pairing():
    """New one-time QR pairing details: (text for the QR code, name, password)."""
    alphabet = string.ascii_lowercase + string.digits
    name = "phonecopy-" + "".join(secrets.choice(alphabet) for _ in range(8))
    password = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(12))
    return f"WIFI:T:ADB;S:{name};P:{password};;", name, password


_QR_M = {1: (10, 1, 16), 2: (16, 1, 28), 3: (26, 1, 44), 4: (18, 2, 32), 5: (24, 2, 43), 6: (16, 4, 27)}
_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34]}   # error level M, versions 1-6


def _gf_tables():
    exp, log, x = [0] * 512, [0] * 256, 1
    for i in range(255):
        exp[i], log[x] = x, i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_EXP, _LOG = _gf_tables()


def _gf_mul(a, b):
    return 0 if not a or not b else _EXP[_LOG[a] + _LOG[b]]


def _rs_remainder(data, degree):
    gen = [1]
    for i in range(degree):
        nxt = [0] * (len(gen) + 1)
        for j, coef in enumerate(gen):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, _EXP[i])
        gen = nxt
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for i in range(degree):
            rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def qr_matrix(text):
    """A QR code (error correction M, byte mode, versions 1-6) as rows of True (dark) / False (light)."""
    data = text.encode("utf-8")
    for version in range(1, 7):
        ec, blocks, per = _QR_M[version]
        if 12 + 8 * len(data) <= blocks * per * 8:
            break
    else:
        raise ValueError("Text too long for the QR code")
    capacity = blocks * per
    bits = "0100" + format(len(data), "08b") + "".join(format(b, "08b") for b in data)
    bits += "0" * min(4, capacity * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    pad = 0
    while len(words) < capacity:
        words.append((0xEC, 0x11)[pad % 2])
        pad += 1
    dblocks = [words[i * per:(i + 1) * per] for i in range(blocks)]
    eblocks = [_rs_remainder(b, ec) for b in dblocks]
    stream = [b[i] for i in range(per) for b in dblocks] + [b[i] for i in range(ec) for b in eblocks]
    payload = [(w >> (7 - k)) & 1 for w in stream for k in range(8)]

    size = 17 + 4 * version
    dark = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(x, y, value):
        dark[y][x], fixed[y][x] = value, True

    def finder(cx, cy):
        for dy in range(-1, 8):
            for dx in range(-1, 8):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, 0 <= dx <= 6 and 0 <= dy <= 6 and (dx in (0, 6) or dy in (0, 6) or (2 <= dx <= 4 and 2 <= dy <= 4)))
    finder(0, 0)
    finder(size - 7, 0)
    finder(0, size - 7)
    for i in range(8, size - 8):
        put(i, 6, i % 2 == 0)
        put(6, i, i % 2 == 0)
    centres = _QR_ALIGN[version]
    for cy in centres:
        for cx in centres:
            if (cx, cy) in ((6, 6), (6, centres[-1]), (centres[-1], 6)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def draw_format(mask):
        data5 = (0 << 3) | mask            # error level M = 00
        rem = data5
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        fmt = ((data5 << 10) | rem) ^ 0x5412
        bit = lambda i: (fmt >> i) & 1 == 1   # noqa: E731
        for i in range(0, 6):
            put(8, i, bit(i))
        put(8, 7, bit(6))
        put(8, 8, bit(7))
        put(7, 8, bit(8))
        for i in range(9, 15):
            put(14 - i, 8, bit(i))
        for i in range(0, 8):
            put(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            put(8, size - 15 + i, bit(i))
        put(8, size - 8, True)
    draw_format(0)   # reserves the format areas before the data is placed

    k = 0
    for right in range(size - 1, 0, -2):
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fixed[y][x] and k < len(payload):
                    dark[y][x] = payload[k] == 1
                    k += 1

    masks = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
             lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
             lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0]

    def penalty():
        score, rows = 0, dark
        cols = [[dark[y][x] for y in range(size)] for x in range(size)]
        for lines in (rows, cols):
            for line in lines:
                run = 1
                for i in range(1, size):
                    if line[i] == line[i - 1]:
                        run += 1
                        if run == 5:
                            score += 3
                        elif run > 5:
                            score += 1
                    else:
                        run = 1
                text = "".join("1" if v else "0" for v in line)
                score += 40 * (text.count("10111010000") + text.count("00001011101"))
        for y in range(size - 1):
            for x in range(size - 1):
                if dark[y][x] == dark[y][x + 1] == dark[y + 1][x] == dark[y + 1][x + 1]:
                    score += 3
        total = sum(v for row in dark for v in row)
        score += (abs(total * 20 - size * size * 10) // (size * size)) * 10
        return score

    base = [row[:] for row in dark]
    best_mask, best_score = 0, None
    for m in range(8):
        for y in range(size):
            for x in range(size):
                dark[y][x] = base[y][x] != (masks[m](x, y) and not fixed[y][x])
        draw_format(m)
        s = penalty()
        if best_score is None or s < best_score:
            best_mask, best_score = m, s
    for y in range(size):
        for x in range(size):
            dark[y][x] = base[y][x] != (masks[best_mask](x, y) and not fixed[y][x])
    draw_format(best_mask)
    return dark


# ---------- live streaming of phone files ----------

class PhoneStream:
    """Serves phone files on 127.0.0.1 with byte ranges, so a video can play while it is being read.

    Every request starts one `adb exec-out` that reads only the bytes asked for. ffmpeg and ffplay
    open the address like a web video, so they can start at once and jump anywhere, and only the
    part that is actually watched is read from the phone.
    """

    def __init__(self):
        import http.server
        import socketserver
        self.files, self.tokens = {}, {}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def _entry(self):
                # Only Phone Copy's own players may read: the Host must be this server (a web page that
                # points its own domain at 127.0.0.1, "DNS rebinding", sends its domain here), and the
                # address must carry the random secret given out by url().
                host = (self.headers.get("Host") or "").strip().lower()
                if host not in (f"127.0.0.1:{outer.port}", f"localhost:{outer.port}"):
                    return None
                if self.headers.get("Origin"):           # browsers send this; ffmpeg and ffplay don't
                    return None
                return outer.files.get(self.path.split("?", 1)[0].lstrip("/").split("/", 1)[0])

            def do_HEAD(self):
                self._serve(head_only=True)

            def do_GET(self):
                self._serve(head_only=False)

            def _serve(self, head_only):
                entry = self._entry()
                if not entry:
                    self.send_error(404)
                    return
                serial, path, size = entry
                start, end = 0, size - 1
                rng = self.headers.get("Range", "")
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                partial = bool(m)
                if m:
                    a, b = m.groups()
                    if a == "" and b:
                        start = max(0, size - int(b))
                    else:
                        start = int(a or 0)
                        if b:
                            end = min(end, int(b))
                if start >= size or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                length = end - start + 1
                self.send_response(206 if partial else 200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if head_only:
                    return
                cmd = [ADB, "-s", serial, "exec-out",
                       f"tail -c +{start + 1} {shlex.quote(path)} | head -c {length}"]
                try:
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                            stdin=subprocess.DEVNULL, bufsize=0)
                except OSError:
                    return
                try:
                    while True:
                        chunk = proc.stdout.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass  # the player jumped somewhere else or was closed
                finally:
                    try:
                        proc.kill()
                        proc.wait(timeout=2)
                    except (OSError, subprocess.TimeoutExpired):
                        pass

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, serial, path, size):
        key = (serial, path, int(size))
        token = self.tokens.get(key)
        if token is None:                       # unguessable, and different every time the app runs
            token = self.tokens[key] = secrets.token_urlsafe(24)
            self.files[token] = key
        return f"http://127.0.0.1:{self.port}/{token}/{urllib.parse.quote(posixpath.basename(path))}"

    def close(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except OSError:
            pass


# ---------- the two sides ----------

class MacSide:
    key = "mac"
    title = "This Mac"
    join = staticmethod(os.path.join)

    def ready(self):
        return True

    def default_path(self):
        downloads = Path.home() / "Downloads"
        return str(downloads if downloads.is_dir() else Path.home())

    def places(self):
        home = Path.home()
        result = [("Home", str(home), "home")]
        glyphs = {"Desktop": "monitor", "Documents": "doc", "Downloads": "download",
                  "Pictures": "image", "Movies": "film", "Music": "music"}
        for name, glyph in glyphs.items():
            if (home / name).is_dir():
                result.append((name, str(home / name), glyph))
        try:
            for vol in sorted(Path("/Volumes").iterdir()):
                if vol.is_dir() and not vol.is_symlink():
                    result.append((vol.name, str(vol), "drive"))
        except OSError:
            pass
        return result

    def crumbs(self, path):
        home = str(Path.home())
        if path == home or path.startswith(home + "/"):
            return build_crumbs(path, os.path.join, "Home", home, "home")
        if path.startswith("/Volumes/"):
            name = path.split("/")[2]
            return build_crumbs(path, os.path.join, name, f"/Volumes/{name}", "drive")
        return build_crumbs(path, os.path.join, "Macintosh HD", "/", "drive")

    def list(self, path, hidden):
        items = []
        with os.scandir(path) as it:
            for e in it:
                if not hidden and e.name.startswith("."):
                    continue
                try:
                    st = e.stat()
                except OSError:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                is_dir = e.is_dir()
                items.append(make_entry(e.name, is_dir, st.st_size, st.st_mtime,
                                        fmt_time(st.st_mtime), e.path))
        return items

    def search(self, root, term, hidden):
        term = term.lower()
        results, deadline = [], time.monotonic() + 8
        home_library = str(Path.home() / "Library")
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if (hidden or not d.startswith("."))
                           and os.path.join(dirpath, d) != home_library]
            for name, is_dir in [(d, True) for d in dirnames] + [(f, False) for f in filenames]:
                if term not in name.lower() or (not hidden and name.startswith(".")):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                results.append(make_entry(name, is_dir, st.st_size, st.st_mtime, fmt_time(st.st_mtime),
                                          full, os.path.relpath(full, root)))
                if len(results) >= SEARCH_LIMIT:
                    return results, True
            if time.monotonic() > deadline:
                return results, True
        return results, False

    def names(self, folder):
        return set(os.listdir(folder))

    def count(self, path):
        return len(os.listdir(path))

    def info_of(self, path):
        """What is at `path`: {"is_dir", "size", "mtime"}, or None if nothing is there."""
        try:
            st = os.stat(path)
        except OSError:
            return None
        is_dir = os.path.isdir(path)
        return {"is_dir": is_dir, "size": None if is_dir else st.st_size, "mtime": st.st_mtime}

    def size_of(self, path):
        """Total size in bytes of a file or folder, or None if it can't be read."""
        try:
            if not os.path.isdir(path) or os.path.islink(path):
                return os.path.getsize(path)
            total = 0
            for root, _dirs, files in os.walk(path):
                for name in files:
                    try:
                        total += os.path.getsize(os.path.join(root, name))
                    except OSError:
                        pass
            return total
        except OSError:
            return None

    def mkdir(self, path):
        os.mkdir(path)

    def rename(self, path, new_name):
        target = os.path.join(os.path.dirname(path), new_name)
        if os.path.exists(target):
            raise RuntimeError(f"“{new_name}” already exists.")
        os.rename(path, target)

    def delete(self, paths):
        """Move to the Trash through Finder, so it can be undone."""
        errors = []
        for p in paths:
            rc, out, err = run(["osascript", "-e", "on run argv",
                                "-e", 'tell application "Finder" to delete (POSIX file (item 1 of argv) as alias)',
                                "-e", "end run", p], timeout=60)
            if rc != 0:
                errors.append(f"{os.path.basename(p)}: {(err or out).strip()}")
        return errors

    def free_space(self, path):
        usage = shutil.disk_usage(path)
        return usage.free, usage.total


class PhoneSide:
    key = "phone"
    title = "Phone"
    join = staticmethod(posixpath.join)

    def __init__(self):
        self.serial = None
        self.model = ""
        self.last_ip = ""          # the phone's Wi-Fi address, used to find it again after the link drops
        self.hw_serial = ""        # its serial number, to be sure a reconnected phone is the same one
        self.last_ips = []         # all its Wi-Fi addresses (IPv4 and IPv6)

    def ready(self):
        return bool(self.serial)

    def default_path(self):
        return "/sdcard"

    def shell(self, command, timeout=120, cancel=None, job=None):
        if not self.serial:
            raise RuntimeError("The phone is not connected.")
        return adb("shell", command, serial=self.serial, timeout=timeout, cancel=cancel, job=job)

    def places(self):
        paths = " ".join(q(p) for _, p, _g in PHONE_PLACES)
        rc, out, _ = self.shell(f'for p in {paths}; do [ -d "$p" ] && echo "$p"; done', timeout=20)
        found = set(out.split("\n"))
        result, labels = [], set()
        for label, path, glyph in PHONE_PLACES:
            if path in found and label not in labels:
                result.append((label, path, glyph))
                labels.add(label)
        rc, out, _ = self.shell("ls /storage", timeout=20)
        for name in out.split():
            if re.fullmatch(r"[0-9A-F]{4}-[0-9A-F]{4}", name):
                result.append(("SD card", f"/storage/{name}", "card"))
        return result

    def crumbs(self, path):
        for prefix in ("/sdcard", "/storage/emulated/0"):
            if path == prefix or path.startswith(prefix + "/"):
                return build_crumbs(path, posixpath.join, "Internal storage", prefix, "phone")
        m = re.match(r"^(/storage/[0-9A-F]{4}-[0-9A-F]{4})(/|$)", path)
        if m:
            return build_crumbs(path, posixpath.join, "SD card", m.group(1), "card")
        return build_crumbs(path, posixpath.join, "Phone", "/", "phone")

    def list(self, path, hidden):
        listing = path.rstrip("/") + "/"  # trailing slash reads through symlinks such as /sdcard
        rc, out, err = self.shell("ls -la " + q(listing), timeout=60)
        items = []
        for line in out.splitlines():
            m = LS_RE.match(line)
            if not m:
                continue
            kind, size, modified, rest = m.groups()
            name = rest.split(" -> ", 1)[0] if kind == "l" else rest
            if name in (".", "..") or (not hidden and name.startswith(".")):
                continue
            mtime, shown = phone_time(modified)
            items.append(make_entry(name, kind in "dl", int(size) if size else None, mtime, shown,
                                    posixpath.join(path, name)))
        if rc != 0 and not items and err.strip():
            raise RuntimeError(err.strip())
        return items

    def search(self, root, term, hidden):
        pattern = q(f"*{term}*")
        cmd = (f"find {q(root.rstrip('/') + '/')} -mindepth 1 -iname {pattern} "
               f"-exec stat -c '%F|%s|%Y|%n' {{}} + 2>/dev/null | head -n {SEARCH_LIMIT + 1}")
        rc, out, err = self.shell(cmd, timeout=120)
        results = []
        base = root.rstrip("/") + "/"
        for line in out.splitlines():
            parts = line.split("|", 3)
            if len(parts) != 4:
                continue
            ftype, size, mtime, full = parts
            full = full.replace("//", "/")
            # A file name with a line break in it could fake extra lines here. Real results always start
            # with a file type, a size and a time, and lie inside the folder that was searched.
            if ftype not in STAT_TYPES or not size.isdigit() or not mtime.isdigit() or not full.startswith(base):
                continue
            rel = full[len(base):]
            if not rel or not phone_path_ok(full):
                continue
            if not hidden and is_hidden_rel(rel):
                continue
            is_dir = ftype == "directory"
            ts = int(mtime) if mtime.isdigit() else 0
            results.append(make_entry(posixpath.basename(full), is_dir,
                                      int(size) if size.isdigit() else None,
                                      ts, fmt_time(ts), full, rel))
        truncated = len(results) > SEARCH_LIMIT
        return results[:SEARCH_LIMIT], truncated

    def names(self, folder):
        return {e["name"] for e in self.list(folder, hidden=True)}

    def count(self, path):
        rc, out, _ = self.shell("ls -A " + q(path.rstrip("/") + "/") + " | wc -l", timeout=30)
        return int(out.strip() or 0)

    def _check(self, result, what):
        rc, out, err = result
        if rc != 0 or err.strip():
            raise RuntimeError((err or out).strip() or f"{what} failed")

    def info_of(self, path):
        """What is at `path` on the phone: {"is_dir", "size", "mtime"}, or None if nothing is there."""
        rc, out, _ = self.shell(f"stat -L -c '%F|%s|%Y' {q(path)}", timeout=20)
        parts = out.strip().split("|")
        if rc != 0 or len(parts) != 3 or not parts[1].isdigit():
            return None
        is_dir = "directory" in parts[0]
        return {"is_dir": is_dir, "size": None if is_dir else int(parts[1]),
                "mtime": float(parts[2]) if parts[2].isdigit() else 0.0}

    def size_of(self, path):
        """Total size in bytes of a file or folder on the phone, or None if it can't be read."""
        rc, out, _ = self.shell(f"find {q(path)} -type f -exec stat -c %s {{}} +", timeout=60)
        sizes = [int(x) for x in out.split() if x.isdigit()]
        if not sizes and rc != 0:
            return None
        return sum(sizes)

    def mkdir(self, path):
        _require_phone_path(path, "New folder")
        self._check(self.shell("mkdir " + q(path)), "New folder")

    def rename(self, path, new_name):
        if not name_ok(new_name):
            raise RuntimeError("That name can't be used.")
        _require_phone_path(path, "Rename")
        target = posixpath.join(posixpath.dirname(path), new_name)
        rc, out, _ = self.shell(f"[ -e {q(target)} ] && echo EXISTS")
        if "EXISTS" in out:
            raise RuntimeError(f"“{new_name}” already exists.")
        self._check(self.shell(f"mv {q(path)} {q(target)}"), "Rename")

    def delete(self, paths):
        errors = []
        for p in paths:
            if not phone_path_ok(p):
                errors.append(f"{p}: not deleted, it is a protected or unsafe place on the phone")
                continue
            rc, out, err = self.shell("rm -rf " + q(p), timeout=600)
            if rc != 0 or err.strip():
                errors.append(f"{posixpath.basename(p)}: {(err or out).strip()}")
        return errors

    def free_space(self, path):
        rc, out, _ = self.shell("df -k " + q(path.rstrip("/") + "/"), timeout=20)
        lines = [l for l in out.splitlines() if l.strip()]
        if len(lines) < 2:
            return None
        nums = [p for p in " ".join(lines[1:]).split() if p.isdigit()]
        if len(nums) < 3:
            return None
        return int(nums[2]) * 1024, int(nums[0]) * 1024


# ---------- copying ----------

class CopyJob:
    """Everything about one running copy: how far it is, how fast, and whether it is paused.

    The copy thread and the window that shows the progress share this object. Pausing freezes the
    adb process that is moving the file (SIGSTOP) and resuming lets it carry on (SIGCONT), so no
    work is lost. Copies inside the phone run on the phone and can't be paused.
    """

    def __init__(self, cancel=None, can_pause=True, direction="", destination=""):
        self.cancel = cancel or threading.Event()
        self.can_pause = can_pause
        self.direction, self.destination = direction, destination
        self.lock = threading.Lock()
        self.state = "preparing"          # preparing, running, paused, waiting, reconnecting, done, failed, cancelled
        self.total = None                 # all bytes to copy, or None when they can't be counted
        self.sizes = []                   # bytes of each item (None where unknown)
        self.finished = 0                 # bytes of items that are done
        self.partial = 0                  # bytes of the item being copied
        self.item_total = None
        self.index = self.count = 0
        self.name = ""
        self.ok_count = self.fail_count = 0
        self.skip_count = self.replace_count = 0
        self.proc = None
        self.paused = False
        self.t_start = time.monotonic()
        self.t_end = None
        self.pause_began = None
        self.paused_for = 0.0
        self.samples = []
        self.retries = 0                  # items started again after the phone reconnected
        self.lost_at = None               # when the link to the phone dropped (while reconnecting)

    # ----- progress -----

    def done_bytes(self):
        return self.finished + self.partial

    def fraction(self):
        if self.state == "done":
            return 1.0
        if not self.total:
            return None
        return min(1.0, self.done_bytes() / self.total)

    def _sample(self):
        now = time.monotonic()
        self.samples.append((now, self.done_bytes()))
        while self.samples and now - self.samples[0][0] > 6:
            self.samples.pop(0)

    def set_partial(self, n):
        with self.lock:
            if self.item_total:
                n = min(n, self.item_total)
            self.partial = max(0, n)
            self._sample()

    def add_partial(self, n):
        with self.lock:
            self.partial += n
            self._sample()

    def speed(self):
        """Bytes per second over the last few seconds (0 while paused)."""
        with self.lock:
            if self.paused or self.state not in ("running",) or len(self.samples) < 2:
                return 0.0
            (t0, b0), (t1, b1) = self.samples[0], self.samples[-1]
            return max(0.0, (b1 - b0) / (t1 - t0)) if t1 - t0 >= 0.3 else 0.0

    def seconds_left(self):
        speed = self.speed()
        if not speed or not self.total:
            return None
        return max(0.0, (self.total - self.done_bytes()) / speed)

    def elapsed(self):
        end = self.t_end or time.monotonic()
        paused = self.paused_for + ((time.monotonic() - self.pause_began) if self.pause_began else 0.0)
        return max(0.0, end - self.t_start - paused)

    # ----- steps used by copy_items -----

    def prepare(self, src, items):
        """Work out how many bytes will be copied (so the bar can show a percentage)."""
        sizes, deadline = [], time.monotonic() + 60
        for item in items:
            n = item.get("size") if not item["is_dir"] else None
            if n is None and time.monotonic() < deadline and not self.cancel.is_set():
                n = src.size_of(item["path"])
            sizes.append(n)
        with self.lock:
            self.sizes = sizes
            self.total = None if any(n is None for n in sizes) else sum(sizes)
            self.t_start = time.monotonic()
            if self.state == "preparing":
                self.state = "running"

    def start_item(self, index, count, name, size):
        with self.lock:
            self.index, self.count, self.name = index, count, name
            self.item_total, self.partial = size, 0

    def end_item(self, ok, skipped=False, replaced=False):
        with self.lock:
            if skipped:
                self.skip_count += 1
            elif ok:
                self.finished += self.item_total if self.item_total is not None else self.partial
                self.ok_count += 1
                self.replace_count += 1 if replaced else 0
            else:
                self.fail_count += 1
            self.partial = 0
            self._sample()

    def end(self):
        with self.lock:
            self.t_end = time.monotonic()
            if self.paused:
                self.paused_for += time.monotonic() - (self.pause_began or self.t_end)
                self.paused, self.pause_began = False, None
            if self.cancel.is_set() and self.ok_count + self.skip_count < self.count:
                self.state = "cancelled"
            elif self.fail_count:
                self.state = "failed"
            else:
                self.state = "done"

    # ----- pause / resume / stop -----

    def register(self, proc):
        with self.lock:
            self.proc = proc
            if self.paused:
                self._signal(signal.SIGSTOP)

    def unregister(self, proc):
        with self.lock:
            if self.proc is proc:
                self.proc = None

    def _signal(self, sig):
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.kill(self.proc.pid, sig)
            except OSError:
                pass

    def pause(self):
        with self.lock:
            if self.paused or not self.can_pause or self.state != "running":
                return False
            self.paused, self.state = True, "paused"
            self.pause_began = time.monotonic()
            self._signal(signal.SIGSTOP)
            return True

    def resume(self):
        with self.lock:
            if not self.paused:
                return False
            self._signal(signal.SIGCONT)
            self.paused_for += time.monotonic() - (self.pause_began or time.monotonic())
            self.paused, self.pause_began, self.state = False, None, "running"
            self.samples.clear()
            return True

    def stop(self):
        self.cancel.set()
        self.resume()

    def wait_if_paused(self):
        while self.paused and not self.cancel.is_set():
            time.sleep(0.1)


def _watch_item(job, dst, target, is_dir, stop):
    """While one item is being copied, keep checking how much of it has arrived."""
    interval = 1.2 if dst.key == "phone" else (1.5 if is_dir else 0.4)
    while not stop.wait(interval):
        if job.paused:
            continue
        try:
            n = dst.size_of(target)
        except Exception:
            n = None
        if n is not None:
            job.set_partial(n)


RETRIES = 3                    # times one item is started again after the phone came back


def _guard_link(job, serial, stop, lost, quiet=15.0):
    """While one item is being copied: when nothing has arrived for a while, check the phone still answers.
    If it doesn't, stop the adb process (it could otherwise wait for minutes on a dead Wi-Fi link)."""
    last, since = job.done_bytes(), time.monotonic()
    while not stop.wait(2.0):
        now = job.done_bytes()
        if now != last or job.paused:
            last, since = now, time.monotonic()
            continue
        if time.monotonic() - since < quiet:
            continue
        if link_ok(serial):
            since = time.monotonic()
            continue
        lost.set()
        with job.lock:
            job._signal(signal.SIGKILL)
        return


def _swap_in(dst, temp, final):
    """Put the freshly copied `temp` in place of `final`; the old one is only removed after the new one is in."""
    if dst.key == "mac":
        old = final + ".phonecopy-old"
        try:
            os.replace(final, old)
            try:
                os.replace(temp, final)
            except OSError:
                os.replace(old, final)
                raise
            if os.path.isdir(old) and not os.path.islink(old):
                shutil.rmtree(old, ignore_errors=True)
            else:
                os.remove(old)
        except OSError as exc:
            return False, str(exc)
        return True, ""
    old = final + ".phonecopy-old"
    if not (phone_path_ok(final) and phone_path_ok(temp)):
        return False, "Refused: not a safe place to replace on the phone."
    cmd = (f"mv {q(final)} {q(old)} && (mv {q(temp)} {q(final)} || (mv {q(old)} {q(final)}; exit 1)) "
           f"&& rm -rf {q(old)}")
    rc, out, err = dst.shell(cmd, timeout=300)
    return rc == 0, "" if rc == 0 else (err or out).strip() or "Could not replace the existing item."


def _clean_up(dst, path):
    try:
        if dst.key == "phone":
            if phone_path_ok(path):
                dst.shell("rm -rf " + q(path))
        elif os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.lexists(path):
            os.remove(path)
    except Exception:
        pass


def find_conflicts(src, dst, items, dest_dir, taken=None):
    """Indexes of items whose name already exists in `dest_dir`, apart from a copy into its own folder."""
    taken = dst.names(dest_dir) if taken is None else taken
    clashes = []
    for i, item in enumerate(items):
        if item["name"] not in taken:
            continue
        if src.key == dst.key and item["path"].rstrip("/") == dst.join(dest_dir, item["name"]).rstrip("/"):
            continue                      # copying a file into the folder it is already in: always makes a copy
        clashes.append(i)
    return clashes


def copy_items(src, dst, items, dest_dir, cancel, progress, job=None, resolver=None):
    """Copy `items` from side `src` into `dest_dir` on side `dst`. Returns one result per item.

    When a name already exists in the destination, `resolver(item, existing, incoming, more)` is asked what
    to do. It returns (choice, apply_to_all) with choice "replace", "skip", "both" or "cancel". Without a
    resolver every clash keeps both, the new one getting " copy" added to its name."""
    job = job or CopyJob(cancel)
    taken = dst.names(dest_dir)
    results = []
    job.count = len(items)
    job.prepare(src, items)
    decisions, remembered = {}, None
    clashes = find_conflicts(src, dst, items, dest_dir, taken) if resolver else []
    for n, idx in enumerate(clashes):
        if cancel.is_set():
            break
        if remembered:
            decisions[idx] = remembered
            continue
        item = items[idx]
        job.name = item["name"]
        job.state = "waiting"                       # the window shows that the copy needs an answer
        try:
            existing = dst.info_of(dst.join(dest_dir, item["name"]))
            incoming = src.info_of(item["path"])
            choice, everywhere = resolver(item, existing, incoming, len(clashes) - n - 1)
        finally:
            job.state = "running"
        if choice == "cancel":
            cancel.set()
            break
        decisions[idx] = choice
        if everywhere:
            remembered = choice
    if any(d == "skip" for d in decisions.values()) and all(s is not None for s in job.sizes):
        job.total = sum(s for i, s in enumerate(job.sizes) if decisions.get(i) != "skip")
    for i, item in enumerate(items, 1):
        base = {"name": item["name"], "saved_as": item["name"], "is_dir": item["is_dir"], "bytes": None,
                "skipped": False, "replaced": False}
        if cancel.is_set():
            results.append({**base, "ok": False, "detail": "Cancelled"})
            job.fail_count += 1
            continue
        choice = decisions.get(i - 1, "both")
        if choice == "skip":
            results.append({**base, "ok": True, "skipped": True, "detail": "Already there"})
            job.end_item(True, skipped=True)
            continue
        job.wait_if_paused()
        size = job.sizes[i - 1] if i - 1 < len(job.sizes) else None
        job.start_item(i, len(items), item["name"], size)
        progress(i, len(items), item["name"])
        if not name_ok(item["name"]):
            results.append({**base, "ok": False, "detail": "This name can't be copied safely."})
            job.end_item(False)
            continue
        if src.key == dst.key and (dest_dir + "/").startswith(item["path"].rstrip("/") + "/"):
            results.append({**base, "ok": False, "detail": "A folder can't be copied into itself."})
            job.end_item(False)
            continue
        replacing = choice == "replace"
        if replacing:
            name = item["name"]
            target = dst.join(dest_dir, "." + name + ".phonecopy-part")       # copied here first, swapped in after
            _clean_up(dst, target)
        else:
            name = unique_name(item["name"], taken)
            taken.add(name)
            target = dst.join(dest_dir, name)
        phone = dst if dst.key == "phone" else src if src.key == "phone" else None
        attempt = 0
        while True:
            attempt += 1
            stop, lost = threading.Event(), threading.Event()
            if phone is not None:
                threading.Thread(target=_watch_item, args=(job, dst, target, item["is_dir"], stop), daemon=True).start()
                threading.Thread(target=_guard_link, args=(job, phone.serial, stop, lost), daemon=True).start()
            try:
                ok, detail = copy_one(src, dst, item, target, cancel, job)
            except Exception as exc:
                ok, detail = False, str(exc)
            finally:
                stop.set()
            if ok or cancel.is_set() or phone is None:
                break
            if not (lost.is_set() or friendly_error(detail) == CONNECTION_LOST or not link_ok(phone.serial)):
                detail = friendly_error(detail, "Could not copy it.")
                break
            # the phone dropped off (Wi-Fi switched off, cable pulled): wait for it, then copy this item again
            detail = CONNECTION_LOST
            if attempt > RETRIES:
                break
            with job.lock:
                job.state, job.lost_at = "reconnecting", time.monotonic()
            back = wait_for_phone(phone, cancel)
            with job.lock:
                if job.state == "reconnecting":
                    job.state = "running"
                job.samples.clear()
            if not back:
                break
            _clean_up(dst, target)                  # the half-copied item is useless: start it again
            job.set_partial(0)
            job.retries += 1
        if not ok and detail == CONNECTION_LOST and not cancel.is_set():
            _clean_up(dst, target)
        if replacing:
            if ok:
                ok, detail = _swap_in(dst, target, dst.join(dest_dir, name))
            if not ok:
                _clean_up(dst, target)                                         # the original stays untouched
        if ok and src.key == "phone" and dst.key == "mac":
            quarantine(dst.join(dest_dir, name))            # Gatekeeper checks it like a download
        job.end_item(ok, replaced=replacing)
        results.append({**base, "saved_as": name, "ok": ok, "detail": detail, "replaced": replacing and ok,
                        "bytes": size if size is not None else None})
    job.end()
    return results


def _copy_file_local(src, dst, job):
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while True:
            if job is not None:
                job.wait_if_paused()
                if job.cancel.is_set():
                    raise InterruptedError("Cancelled")
            chunk = fin.read(1 << 20)
            if not chunk:
                break
            fout.write(chunk)
            if job is not None:
                job.add_partial(len(chunk))
    shutil.copystat(src, dst)


def _copy_local(item, target, job):
    """Copy on this Mac in small steps, so progress shows and the copy can be paused or stopped."""
    if not item["is_dir"]:
        return _copy_file_local(item["path"], target, job)
    os.makedirs(target)
    for root, dirs, files in os.walk(item["path"]):
        rel = os.path.relpath(root, item["path"])
        out = target if rel == "." else os.path.join(target, rel)
        os.makedirs(out, exist_ok=True)
        for name in files:
            s, d = os.path.join(root, name), os.path.join(out, name)
            if os.path.islink(s):
                os.symlink(os.readlink(s), d)
            else:
                _copy_file_local(s, d, job)
    shutil.copystat(item["path"], target)


def copy_one(src, dst, item, target, cancel, job=None):
    if src.key == "mac" and dst.key == "mac":
        try:
            _copy_local(item, target, job)
            return True, ""
        except InterruptedError:
            rc, out, err = -1, "", "Cancelled"
        except OSError as exc:
            return False, str(exc)
    elif src.key == "mac":
        rc, out, err = adb("push", item["path"], target, serial=dst.serial, timeout=None, cancel=cancel, job=job)
    elif dst.key == "mac":
        rc, out, err = adb("pull", item["path"], target, serial=src.serial, timeout=None, cancel=cancel, job=job)
    else:
        rc, out, err = src.shell(f"cp -r {q(item['path'])} {q(target)}", timeout=None, cancel=cancel, job=job)
        if rc == 0 and err.strip():
            rc = 1
    if cancel.is_set():  # remove the half-copied item
        if dst.key == "phone":
            if phone_path_ok(target):
                dst.shell("rm -rf " + q(target))
        elif os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        elif os.path.exists(target):
            os.remove(target)
        return False, "Cancelled"
    return rc == 0, "" if rc == 0 else (err or out).strip()
