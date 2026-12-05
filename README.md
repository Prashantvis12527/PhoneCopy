# Phone Copy

Browse, preview and copy files between your Mac and an Android phone, by USB cable or over Wi-Fi (wireless debugging).

## Install

1. Download **Phone-Copy.dmg** from the [latest release](https://github.com/Prashantvis12527/PhoneCopy/releases/latest).
   It runs on Macs with Apple Silicon (M1 or newer) and macOS 11 or later.
2. Open the DMG and drag **Phone Copy** into **Applications**. Nothing else to install: adb and ffmpeg are
   inside the app.
3. Open Phone Copy. The app isn't signed with an Apple Developer ID yet, so the first time macOS says it
   can't check it. Click **Done**, then open **System Settings › Privacy & Security**, scroll down and click
   **Open Anyway** next to "Phone Copy" (on older macOS: right-click the app and choose **Open**). After that
   it opens normally.
4. On the phone: turn on **Developer options › USB debugging**, plug in the cable and tap **Allow**. For Wi-Fi,
   click **Wi-Fi** in the app and follow the steps. When macOS asks whether Phone Copy may find devices on your
   local network, click **Allow**. If you clicked Don't Allow, the Wi-Fi window says so and has a button to
   **System Settings › Privacy & Security › Local Network**, where you can turn Phone Copy on.

## Run from source

```bash
python3 phone_copy.py
```

Needs: Python 3.10+ with tkinter, `adb` (Android platform-tools) and, for video, `ffmpeg`
(`brew install ffmpeg`). Pillow is optional (sharper file icons and smoother video).
On the phone: enable USB debugging and tap **Allow** the first time.

## How it works

1. Choose **This Mac** or **Phone**, browse with the Places sidebar, breadcrumbs, filter box (Enter searches
   subfolders) and sortable columns.
2. **List or grid:** the switch next to the filter box (⌃⌘1 / ⌃⌘2) shows the folder as a list or as a grid
   of tiles with real thumbnails of photos and videos (and, on the Mac, PDFs and Office files). Thumbnails are
   made in the background, the ones on screen first, and kept in `~/Library/Caches/com.phonecopy.app` so the
   folder opens instantly next time. The options button beside it (also the **View** menu) has the icon size
   (⌘+ / ⌘−), **Sort By** name, kind, size or date (ascending or descending, folders first or mixed), **Show**
   only photos, videos, music, documents or archives, hidden files, and the preview panel (⌃⌘P). The choices
   are remembered.
3. Click a file to preview it. Videos play inside the app, with a larger window behind the expand button.
4. Select files and press **Copy to…** to choose the destination, or press **Copy**, go anywhere, **Paste here**.
5. **History** (⌘H) is a window of its own: totals at the top (transfers, data copied, success rate, failed),
   the live copy while one runs, and every transfer grouped by day with tabs for All, To phone, To Mac and
   Failed, and a search box. Selecting a transfer shows its details on the right (where it came from, where it
   went, why it failed) with Show in Phone Copy, Show in Finder and Copy path. **Export CSV…** saves the whole
   history as a spreadsheet file.
   Watch a copy live there: a progress bar with percentage, size, speed and time left. **Pause** freezes the
   transfer and **Resume** carries on from the same point; **Cancel** removes the half-copied item. The same progress
   shows in the footer. Pausing isn't possible for copies inside the phone (they run on the phone).
6. **Same name already there:** you are asked whether to **Replace**, **Skip** or **Keep both** (the new one gets
   " copy" added to its name), with a side-by-side look at size and date and a switch to do the same for every other
   clash. Replace copies the new item next to the old one first and swaps it in only after it arrived, so a failed
   copy never destroys the original. Copying a file into the folder it is already in simply makes a copy.
7. **If the phone drops off** (Wi-Fi switched off, cable pulled) during a copy, the progress card says
   "Connection lost · reconnecting…" and the copy waits. When the phone is back, by Wi-Fi or cable, the item that
   was cut off is copied again from the start and the copy carries on. If the phone stays away for 10 minutes the
   item is reported as not copied, and its half-copied part is removed. A phone that was connected over Wi-Fi is
   reconnected by itself for 30 minutes after it drops. (adb's own auto-connect is switched off for the adb service
   the app starts, because it freezes adb when the phone's announced address is stale; a frozen adb service is
   restarted.)
8. **Drag and drop:** drag files or folders from Finder onto the window to copy them to the phone (they go to the
   phone folder you are looking at, or into the folder row you drop them on). Drag rows from the phone list out to
   a Finder window or the Desktop to copy them to the Mac. Dragging copies nothing by itself: the file is copied
   from the phone at the moment you drop it. Several files can be dragged at once.

| Shortcut | Action | Shortcut | Action |
|---|---|---|---|
| ⌘C / ⌘V | Copy / paste here | ⇧⌘C | Copy to… |
| ⌘1 / ⌘2 | This Mac / Phone | ⌘L | Type a path |
| ⌘[ / ⌘↑ | Back / enclosing folder | ⌘F | Search |
| ⌘N | New folder | ⌘H | History |
| ⌘⌫ | Delete (Mac: Trash, phone: permanent) | ⌘R | Refresh |
| ⌃⌘1 / ⌃⌘2 | List / grid view | ⌘+ / ⌘− | Bigger / smaller grid icons |
| ⌃⌘P | Show or hide the preview | | |

**View › Appearance** switches between Match System, Light and Dark (applies after a restart).

## Security

See [SECURITY.md](SECURITY.md) for the security audit, what was fixed, and how to report a problem.

## Files

| File | What it holds |
|---|---|
| `phone_copy.py` | The app: browser, preview, video player, destination picker, history |
| `ui_kit.py` | Design tokens (light and dark), fonts, vector icons and the custom widgets |
| `macdnd.py` | Drag and drop between Finder and the window (macOS only, through AppKit). Set `PHONECOPY_DND_LOG=/path/file` to log what it does |
| `core.py` | adb access, the Mac and Phone sides, copying, video probing (no UI code) |
| `test_phone_copy.py` | Self-test: contrast, clipping, every feature on the Mac, and on the phone if connected |

Run the checks with `python3 test_phone_copy.py` (or one group: `core`, `layout`, `mac`, `progress`, `dnd`, `conflicts`, `views`, `security`, `reconnect`, `loading`, `video`, `phone`).
They use temporary settings and history and clean up after themselves.

## Making the Mac app

```bash
python3 packaging/build_app.py
```

Creates `dist/Phone Copy.app` (icon, bundle id `com.phonecopy.app`, light and dark mode, Retina) and
`dist/Phone-Copy.dmg` with a shortcut to Applications. Needs PyInstaller (`pip install pyinstaller`).
Drag the app to Applications to install it.

- `adb`, `ffmpeg`, `ffprobe` and `ffplay` are copied into the app (`Contents/MacOS/tools`) with every library
  they load, rewired to the copies, so the app needs nothing from Homebrew. The build takes them from the
  Mac it runs on, so install them there first: `brew install android-platform-tools ffmpeg`.
  `Phone Copy.app/Contents/MacOS/Phone Copy --check-tools` shows which tools the app uses
  (`PHONECOPY_BUNDLED_ONLY=1` makes it use only the bundled ones).
- ffmpeg always comes from the app. adb comes from the Mac when it already has one (Homebrew, Android Studio),
  because two different adb versions keep stopping each other's background service; otherwise from the app.
- Licences: ffmpeg is GPL-3.0-or-later and adb is Apache-2.0; their licence texts and where to get their
  source are in `Contents/Resources/licenses` (see `packaging/THIRD_PARTY.md`).
- Built on Apple Silicon, the app runs on Apple Silicon Macs (M1 or newer).
- It is signed ad hoc, so it runs on the Mac that built it. If macOS blocks it on another Mac, right-click it
  and choose Open. Handing it to other people without that warning needs an Apple Developer ID certificate
  and notarization.
- macOS asks permission the first time the app opens Desktop, Documents or Downloads, or moves a file to the
  Trash through Finder.

