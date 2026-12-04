# Third-party software in Phone Copy

Phone Copy runs these programs as separate tools. They are copied into the app unchanged, so it works
without installing anything else.

## FFmpeg (ffmpeg, ffprobe, ffplay and their libraries)

- Used for video previews, playback and thumbnails.
- Licence: GNU General Public License version 3 or later (this build includes GPL parts such as x264 and
  x265). The licence texts are in this folder (`ffmpeg-COPYING.GPLv3` and the others).
- Source code: https://ffmpeg.org/download.html (release archives: https://ffmpeg.org/releases/).
  The build recipe used, with the exact version and every library it includes:
  https://github.com/Homebrew/homebrew-core/blob/HEAD/Formula/f/ffmpeg.rb
- The libraries in `Contents/MacOS/tools/lib` come from Homebrew; each one's source and licence is listed in
  its Homebrew formula at https://formulae.brew.sh

## Android Debug Bridge (adb), from Android SDK Platform-Tools

- Used to talk to the phone.
- Licence: Apache License 2.0 and others, see `android-platform-tools-NOTICE.txt`.
- Source code: https://android.googlesource.com/platform/packages/modules/adb/

If a Mac already has its own adb (from Homebrew or Android Studio), Phone Copy uses that one, so the two
don't compete; otherwise it uses the copy inside the app.
