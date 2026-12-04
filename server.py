#!/usr/bin/env python3
"""Small local file manager for an Android device connected over adb.

Runs a web UI on http://127.0.0.1:8765 (localhost only). All device access goes
through the `adb` command-line tool. Python standard library only.
"""
import json
import os
import posixpath
import re
import shlex
import subprocess
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8765"))
ADB = os.environ.get("ADB", "adb")
DEFAULT_DEVICE_PATH = "/sdcard"
DEFAULT_LOCAL_DIR = os.path.expanduser("~/Downloads/Android")

# One line of `ls -la` output, e.g.
#   drwxrwx--x 2 root sdcard_rw 4096 2024-05-01 10:00 Android
#   -rw-rw---- 1 u0_a1 sdcard_rw 1234 Jan  1 10:00 notes.txt
#   lrwxrwxrwx 1 root root 21 1970-01-01 00:00 sdcard -> /storage/self/primary
LS_RE = re.compile(
    r"^([-dlbcps][-rwxsStT]{9})[@+.]?\s+\d+\s+\S+\s+\S+\s+"
    r"(?:(\d+)\s+)?"
    r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}|[A-Z][a-z]{2}\s+\d+\s+[\d:]+)\s+"
    r"(.*)$"
)


class AppError(Exception):
    pass


# ---------- adb helpers ----------

def run_adb(*args, timeout=600):
    proc = subprocess.run([ADB, *args], capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def list_devices():
    rc, out, err = run_adb("devices", "-l", timeout=20)
    if rc != 0:
        raise AppError(f"adb failed: {err.strip() or out.strip()}")
    devices = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        info = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        devices.append({
            "serial": parts[0],
            "state": parts[1],
            "model": info.get("model", "").replace("_", " "),
        })
    return devices


def require_device(serial):
    if not serial:
        raise AppError("No device selected.")
    for dev in list_devices():
        if dev["serial"] == serial:
            if dev["state"] != "device":
                raise AppError(f"Device {serial} is '{dev['state']}'. Check the USB debugging prompt on the phone.")
            return serial
    raise AppError(f"Device {serial} is not connected.")


def device_shell(serial, command):
    """Run a command in the device shell. `command` is a single string."""
    return run_adb("-s", serial, "shell", command)


def check_path(path):
    if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
        raise AppError(f"Invalid device path: {path!r}")
    return posixpath.normpath(path)


def q(path):
    return shlex.quote(path)


def unique_name(name, taken):
    if name not in taken:
        return name
    stem, ext = os.path.splitext(name)
    n = 1
    while True:
        suffix = " copy" if n == 1 else f" copy {n}"
        candidate = f"{stem}{suffix}{ext}"
        if candidate not in taken:
            return candidate
        n += 1


def list_dir(serial, path):
    path = check_path(path)
    # Trailing slash makes ls read through symlinks such as /sdcard -> /storage/self/primary
    listing = path if path.endswith("/") else path + "/"
    rc, out, err = device_shell(serial, "ls -la " + q(listing))
    entries = []
    for line in out.splitlines():
        m = LS_RE.match(line)
        if not m:
            continue
        perm, size, modified, rest = m.groups()
        kind = {"d": "dir", "l": "link"}.get(perm[0], "file")
        name, target = rest, None
        if kind == "link" and " -> " in rest:
            name, target = rest.split(" -> ", 1)
        if name in (".", ".."):
            continue
        entries.append({
            "name": name,
            "type": kind,
            "size": int(size) if size is not None else None,
            "modified": modified,
            "perm": perm,
            "target": target,
        })
    if rc != 0 and not entries:
        raise AppError(err.strip() or f"Cannot open {path}")
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return {"path": path, "entries": entries}


def existing_names(serial, path):
    try:
        return {e["name"] for e in list_dir(serial, path)["entries"]}
    except AppError:
        return set()


# ---------- operations ----------

def op_paste(body):
    serial = require_device(body.get("serial"))
    dest = check_path(body.get("dest", ""))
    mode = body.get("mode")
    sources = [check_path(p) for p in body.get("sources", [])]
    if mode not in ("copy", "move"):
        raise AppError("Mode must be copy or move.")
    if not sources:
        raise AppError("Nothing to paste.")
    taken = existing_names(serial, dest)
    results = []
    for src in sources:
        name = posixpath.basename(src)
        if posixpath.dirname(src) == dest and mode == "move":
            results.append({"src": src, "ok": False, "error": "Already in this folder."})
            continue
        new_name = unique_name(name, taken)
        taken.add(new_name)
        target = posixpath.join(dest, new_name)
        verb = "cp -r" if mode == "copy" else "mv"
        rc, out, err = device_shell(serial, f"{verb} {q(src)} {q(target)}")
        ok = rc == 0 and not err.strip()
        results.append({"src": src, "target": target, "ok": ok,
                        "error": (err or out).strip() if not ok else None})
    return {"results": results}


def op_delete(body):
    serial = require_device(body.get("serial"))
    paths = [check_path(p) for p in body.get("paths", [])]
    if not paths:
        raise AppError("Nothing to delete.")
    if "/" in paths:
        raise AppError("Refusing to delete the root folder.")
    results = []
    for p in paths:
        rc, out, err = device_shell(serial, "rm -rf " + q(p))
        ok = rc == 0 and not err.strip()
        results.append({"path": p, "ok": ok, "error": (err or out).strip() if not ok else None})
    return {"results": results}


def op_mkdir(body):
    serial = require_device(body.get("serial"))
    parent = check_path(body.get("dir", ""))
    name = body.get("name", "").strip()
    if not name or "/" in name or name in (".", ".."):
        raise AppError("Invalid folder name.")
    target = posixpath.join(parent, name)
    rc, out, err = device_shell(serial, "mkdir " + q(target))
    if rc != 0 or err.strip():
        raise AppError((err or out).strip() or "mkdir failed")
    return {"path": target}


def op_download(body):
    serial = require_device(body.get("serial"))
    local_dir = os.path.expanduser(body.get("local_dir") or DEFAULT_LOCAL_DIR)
    os.makedirs(local_dir, exist_ok=True)
    sources = [check_path(p) for p in body.get("sources", [])]
    if not sources:
        raise AppError("Nothing to download.")
    results = []
    for src in sources:
        name = posixpath.basename(src)
        stem, ext = os.path.splitext(name)
        local = os.path.join(local_dir, name)
        n = 1
        while os.path.exists(local):
            local = os.path.join(local_dir, f"{stem} copy{'' if n == 1 else f' {n}'}{ext}")
            n += 1
        rc, out, err = run_adb("-s", serial, "pull", src, local)
        ok = rc == 0
        results.append({"src": src, "local": local, "ok": ok,
                        "error": (err or out).strip() if not ok else None})
    return {"results": results, "local_dir": local_dir}


def op_upload(query, handler):
    serial = require_device(query.get("serial", [""])[0])
    remote_dir = check_path(query.get("dir", [""])[0])
    name = query.get("name", [""])[0]
    name = posixpath.basename(name.replace("\\", "/")).strip()
    if not name or name in (".", ".."):
        raise AppError("Missing file name.")
    length = int(handler.headers.get("Content-Length", "0"))
    fd, tmp_path = tempfile.mkstemp(prefix="adb-upload-")
    try:
        with os.fdopen(fd, "wb") as f:
            remaining = length
            while remaining > 0:
                chunk = handler.rfile.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        taken = existing_names(serial, remote_dir)
        final = unique_name(name, taken)
        target = posixpath.join(remote_dir, final)
        rc, out, err = run_adb("-s", serial, "push", tmp_path, target)
        if rc != 0:
            raise AppError((err or out).strip() or "push failed")
        return {"path": target, "name": final}
    finally:
        os.unlink(tmp_path)


def op_config():
    return {"default_device_path": DEFAULT_DEVICE_PATH, "default_local_dir": DEFAULT_LOCAL_DIR}


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    server_version = "AdbFiles/1.0"

    def log_message(self, fmt, *args):
        pass  # keep the terminal quiet

    def send_json(self, data, status=200):
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                payload = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        try:
            if url.path == "/api/devices":
                self.send_json({"devices": list_devices()})
            elif url.path == "/api/list":
                serial = require_device(query.get("serial", [""])[0])
                path = query.get("path", [DEFAULT_DEVICE_PATH])[0]
                self.send_json(list_dir(serial, path))
            elif url.path == "/api/config":
                self.send_json(op_config())
            else:
                self.send_json({"error": "Not found"}, 404)
        except AppError as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:  # surface unexpected errors to the UI
            self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        try:
            if url.path == "/api/upload":
                self.send_json(op_upload(query, self))
                return
            body = self.read_json()
            routes = {
                "/api/paste": op_paste,
                "/api/delete": op_delete,
                "/api/mkdir": op_mkdir,
                "/api/download": op_download,
            }
            if url.path not in routes:
                self.send_json({"error": "Not found"}, 404)
                return
            self.send_json(routes[url.path](body))
        except AppError as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:
            self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)


def main():
    url = f"http://{HOST}:{PORT}/"
    print(f"ADB file manager running at {url}  (Ctrl+C to stop)")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
