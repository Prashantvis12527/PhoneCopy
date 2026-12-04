# Security

## Reporting a problem

Please open an issue on GitHub, or for something sensitive, a private security advisory
(Security tab › Report a vulnerability). Say what you did, what happened, and which version you use.

## Audit, 5 December 2026 (version 1.0.2)

What was checked: everything where outside data enters the app — file names and listings from the phone,
commands sent to the phone's shell, the local streaming server, files opened or copied onto the Mac, Wi-Fi
discovery and reconnection, media files given to ffmpeg, and the files the app saves.

### Fixed

| # | Problem | Risk | Fix |
|---|---|---|---|
| 1 | A phone file whose name contains a line break could fake a search result with a *relative* path such as `storage`. Deleting that result would have run `rm -rf storage` from the phone's root, wiping internal storage. | High (data loss) | Search results must be real lines inside the searched folder. Every delete, rename, replace and clean-up refuses relative paths, `..`, and the phone's top folders (`/`, `/sdcard`, `/storage/emulated/0`, SD card roots, `/data`, …). |
| 2 | Phone files opened from the app or copied to the Mac had no quarantine mark, so a script or app planted on the phone (for example `photo.command`) ran with no Gatekeeper warning. | High (code runs on the Mac) | Everything copied from the phone is quarantined like a download. Apps, scripts and shortcuts from the phone are shown in Finder instead of being opened. |
| 3 | The local video-streaming server used addresses derived from the file path, and accepted any Host. A web page could use DNS rebinding to read phone files while the app was open. | Medium (privacy) | Random secret addresses per session, Host must be the server itself, browser requests (with an Origin) are refused, malformed byte ranges rejected. |
| 4 | After the Wi-Fi link dropped, the app reconnected to any device announcing itself and trusted a matching model name. On a shared network a look-alike device could receive a copy that was in progress. | Medium (data sent to the wrong device) | Only the phone's last address is tried, and its serial number must match before a copy carries on; a mismatch is disconnected. |
| 5 | The old browser version (`server.py`) had unauthenticated delete, upload and download endpoints on a fixed local port: any website could trigger them (CSRF). | Medium (only when run by hand) | Removed (`server.py`, `index.html`). |
| 6 | ffmpeg could follow playlists inside media files (`.m3u8` and similar), opening other local files or network addresses. | Low | Local files may only read local files, phone streams only the local server, and playlist-type formats are refused. |
| 7 | Settings and history were saved readable by other user accounts, and not atomically (a crash could wipe the history). The photo-thumbnail cache was readable by other accounts. | Low (privacy) | Saved with owner-only permissions and written atomically; existing files are tightened at start-up; thumbnail cache is owner-only. |
| 8 | History export: a file named like `=HYPERLINK(…)` became a live formula when the CSV was opened in Excel or Numbers. | Low | Such cells are written as plain text. |
| 9 | Copy and open used names from the phone without checking them. | Low (defence in depth) | Names must be plain file names (no `/`, not `.` or `..`). |

All fixes have tests (`python3 test_phone_copy.py security`).

### Known limits

- **Not notarized.** The app is signed ad hoc, so macOS can't confirm who built it. Signing with an Apple
  Developer ID and notarizing would fix that.
- **Bundled tools must be kept up to date.** ffmpeg reads media from the phone, and ffmpeg has had security
  bugs before; rebuild the app after `brew upgrade ffmpeg android-platform-tools` to ship current versions.
- **Folder listings** are read from `ls` output. A file name with a line break can still show a confusing extra
  entry, but only inside the same folder, and the path checks above stop it from touching anything else.
- **Anyone with USB debugging access to the phone, or your Mac account, can already read your files.** Phone
  Copy doesn't add or remove that; keep USB debugging off when you don't use it.
