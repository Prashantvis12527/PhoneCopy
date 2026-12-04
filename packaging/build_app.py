#!/usr/bin/env python3
"""Build "Phone Copy.app" and a .dmg with PyInstaller.

    python3 packaging/build_app.py

Result: dist/Phone Copy.app  and  dist/Phone-Copy.dmg
adb, ffmpeg, ffprobe and ffplay are copied into the app (Contents/MacOS/tools) together with every library
they need, so the app works on a Mac without Homebrew. They are taken from this Mac: install them first with
    brew install android-platform-tools ffmpeg
The app is signed ad hoc, so it runs on the Mac that built it. Giving it to other Macs without a
Gatekeeper warning needs an Apple Developer ID certificate and notarization (see README).
"""
import os
import plistlib
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
NAME = "Phone Copy"
VERSION = "1.0.1"
BUNDLE_ID = "com.phonecopy.app"
DIST = os.path.join(ROOT, "dist")
WORK = os.path.join(ROOT, "build")


def run(*cmd):
    print("+", " ".join(cmd))
    subprocess.run(cmd, check=True)


TOOLS = ("adb", "ffmpeg", "ffprobe", "ffplay")
# Libraries that are loaded at run time (dlopen), so they don't show up in otool's list:
# Homebrew's SDL2 is "sdl2-compat", which opens SDL3 from next to itself.  bundled name -> where to find it
RUNTIME_LIBS = {"libSDL3.dylib": ("/opt/homebrew/opt/sdl3/lib/libSDL3.0.dylib", "/usr/local/opt/sdl3/lib/libSDL3.0.dylib")}
SYSTEM = ("/usr/lib/", "/System/")


def _deps(path):
    """Libraries a Mach-O file loads, as written in it (absolute, @rpath/…, @loader_path/…)."""
    out = subprocess.run(["otool", "-L", path], capture_output=True, text=True, check=True).stdout
    deps = [line.split(" (")[0].strip() for line in out.splitlines() if line.startswith("\t")]  # not headers
    own = subprocess.run(["otool", "-D", path], capture_output=True, text=True).stdout.splitlines()[1:]
    return list(dict.fromkeys(d for d in deps if d and d not in own))


def _rpaths(path):
    out = subprocess.run(["otool", "-l", path], capture_output=True, text=True, check=True).stdout.splitlines()
    return [out[i + 2].split("path ")[1].split(" (")[0] for i, l in enumerate(out) if "LC_RPATH" in l]


def _resolve(dep, loader):
    """Turn a reference into a real file path, relative to the file (`loader`) that contains it."""
    base = os.path.dirname(loader)
    if dep.startswith("@loader_path/") or dep.startswith("@executable_path/"):
        return os.path.realpath(os.path.join(base, dep.split("/", 1)[1]))
    if dep.startswith("@rpath/"):
        for rp in _rpaths(loader):
            rp = rp.replace("@loader_path", base).replace("@executable_path", base)
            cand = os.path.join(rp, dep[len("@rpath/"):])
            if os.path.exists(cand):
                return os.path.realpath(cand)
        raise RuntimeError(f"can't find {dep} for {loader}")
    return os.path.realpath(dep)


def bundle_tools(app):
    """Copy adb and ffmpeg's tools with all their non-system libraries into the app, and point every
    reference at the copies (@loader_path), so nothing from Homebrew is needed at run time."""
    sys.path.insert(0, ROOT)
    import core
    dest = os.path.join(app, "Contents", "MacOS", "tools")
    libdir = os.path.join(dest, "lib")
    os.makedirs(libdir, exist_ok=True)
    sources = {}
    for name in TOOLS:
        src = core.find_tool(name)
        if not src:
            raise SystemExit(f"{name} not found. Install it first:  brew install android-platform-tools ffmpeg")
        sources[name] = os.path.realpath(src)
    libs, alias = {}, {}           # bundled name -> source;  name a reference uses -> bundled name
    todo = [s for n, s in sources.items() if n != "adb"]                 # adb is self-contained
    for bundled_name, candidates in RUNTIME_LIBS.items():
        src = next((c for c in candidates if os.path.exists(c)), None)
        if src is None:
            raise SystemExit(f"{bundled_name} not found (ffplay needs it). Install it:  brew install sdl3")
        libs[bundled_name] = os.path.realpath(src)
        alias[bundled_name] = alias[os.path.basename(src)] = bundled_name
        todo.append(os.path.realpath(src))
    while todo:                                                          # walk the whole library tree
        loader = todo.pop()
        for dep in _deps(loader):
            if dep.startswith(SYSTEM):
                continue
            real = _resolve(dep, loader)
            name = os.path.basename(real)
            alias[os.path.basename(dep)] = name
            if name not in libs:
                libs[name] = real
                todo.append(real)
    copied = []
    for name, src in sources.items():
        out = os.path.join(dest, name)
        shutil.copy2(src, out)
        copied.append((out, "lib/"))
    for name, src in libs.items():
        out = os.path.join(libdir, name)
        shutil.copy2(src, out)
        copied.append((out, ""))
    for path, prefix in copied:
        os.chmod(path, 0o755)
        subprocess.run(["codesign", "--remove-signature", path], capture_output=True)
        args = []
        for dep in _deps(path):
            if dep.startswith(SYSTEM):
                continue
            args += ["-change", dep, f"@loader_path/{prefix}{_bundled_name(dep, path, alias)}"]
        if not prefix:
            args += ["-id", f"@loader_path/{os.path.basename(path)}"]
        if args:
            subprocess.run(["install_name_tool", *args, path], check=True, capture_output=True)
        for rp in _rpaths(path):
            subprocess.run(["install_name_tool", "-delete_rpath", rp, path], capture_output=True)
        run("codesign", "--force", "--sign", "-", path)
    # what has to travel with them: licences and where their source code is
    lic = os.path.join(app, "Contents", "Resources", "licenses")
    os.makedirs(lic, exist_ok=True)
    ff_root = os.path.dirname(os.path.dirname(sources["ffmpeg"]))
    for f in ("COPYING.GPLv3", "COPYING.GPLv2", "COPYING.LGPLv2.1", "COPYING.LGPLv3", "LICENSE.md"):
        if os.path.exists(os.path.join(ff_root, f)):
            shutil.copy2(os.path.join(ff_root, f), os.path.join(lic, "ffmpeg-" + f))
    notice = os.path.join(os.path.dirname(sources["adb"]), "NOTICE.txt")
    if os.path.exists(notice):
        shutil.copy2(notice, os.path.join(lic, "android-platform-tools-NOTICE.txt"))
    shutil.copy2(os.path.join(HERE, "THIRD_PARTY.md"), os.path.join(lic, "THIRD_PARTY.md"))
    for name, src in sorted(libs.items()):
        print(f"   bundled {name}  ({src})")
    return dest


def _bundled_name(dep, path, alias):
    """For a copied file, the bundled library a reference means (references may be absolute or @rpath)."""
    name = alias.get(os.path.basename(dep))
    if name:
        return name
    raise RuntimeError(f"{path} needs {dep}, which was not bundled")


def main():
    icon = os.path.join(HERE, "icon.icns")
    if not os.path.exists(icon):
        run(sys.executable, os.path.join(HERE, "make_icon.py"))
    shutil.rmtree(DIST, ignore_errors=True)
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
        "--name", NAME, "--icon", icon, "--osx-bundle-identifier", BUNDLE_ID,
        "--distpath", DIST, "--workpath", WORK, "--specpath", WORK,
        "--paths", ROOT, "--hidden-import", "PIL._tkinter_finder",
        os.path.join(ROOT, "phone_copy.py"))

    app = os.path.join(DIST, NAME + ".app")
    plist_path = os.path.join(app, "Contents", "Info.plist")
    with open(plist_path, "rb") as f:
        info = plistlib.load(f)
    info.update({
        "CFBundleName": NAME, "CFBundleDisplayName": NAME,
        "CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
        "LSApplicationCategoryType": "public.app-category.utilities",
        "NSHumanReadableCopyright": "Phone Copy",
        # texts macOS shows when asking permission
        "NSDesktopFolderUsageDescription": "Phone Copy shows the files in your Desktop folder so you can copy them to your phone.",
        "NSDocumentsFolderUsageDescription": "Phone Copy shows the files in your Documents folder so you can copy them to your phone.",
        "NSDownloadsFolderUsageDescription": "Phone Copy shows your Downloads folder and saves files copied from your phone there.",
        "NSRemovableVolumesUsageDescription": "Phone Copy can copy files to and from external drives.",
        "NSLocalNetworkUsageDescription": "Phone Copy connects to your Android phone over your Wi-Fi network when you use Wireless debugging.",
        "NSBonjourServices": ["_adb-tls-pairing._tcp", "_adb-tls-connect._tcp", "_adb._tcp"],
        "NSAppleEventsUsageDescription": "Phone Copy asks Finder to move deleted files to the Trash so you can undo it.",
    })
    with open(plist_path, "wb") as f:
        plistlib.dump(info, f)

    bundle_tools(app)
    run("codesign", "--force", "--deep", "--sign", "-", app)
    run("codesign", "--verify", "--deep", "--strict", app)

    shutil.rmtree(os.path.join(DIST, NAME), ignore_errors=True)   # PyInstaller's loose folder; the .app is the product

    # .dmg with the app and a shortcut to Applications
    stage = os.path.join(WORK, "dmg")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    shutil.copytree(app, os.path.join(stage, NAME + ".app"), symlinks=True)
    os.symlink("/Applications", os.path.join(stage, "Applications"))
    dmg = os.path.join(DIST, "Phone-Copy.dmg")
    run("hdiutil", "create", "-volname", NAME, "-srcfolder", stage, "-ov", "-format", "UDZO", dmg)
    shutil.rmtree(WORK, ignore_errors=True)
    print("\nBuilt:", app, "\n       ", dmg)


if __name__ == "__main__":
    main()
