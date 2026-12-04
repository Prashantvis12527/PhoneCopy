#!/usr/bin/env python3
"""Build "Phone Copy.app" and a .dmg with PyInstaller.

    python3 packaging/build_app.py

Result: dist/Phone Copy.app  and  dist/Phone-Copy.dmg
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
VERSION = "1.0.0"
BUNDLE_ID = "com.phonecopy.app"
DIST = os.path.join(ROOT, "dist")
WORK = os.path.join(ROOT, "build")


def run(*cmd):
    print("+", " ".join(cmd))
    subprocess.run(cmd, check=True)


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
