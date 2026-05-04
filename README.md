# Flipper Music Remote

Control Spotify or Apple Music from a Flipper Zero.

![Flipper Music Remote preview](assets/preview.jpg)

Flipper Music Remote is an external Flipper app plus a small macOS bridge. The
Flipper shows the current track, artist, album, progress, and a tiny monochrome
dithered album cover. The buttons control playback and volume, while the Mac
bridge handles Spotify / Apple Music automation and streams state over RPC.

## Disclaimer

This is an experimental Flipper app and host bridge. It works, but it may still
be buggy, can disconnect, and may occasionally crash or lock up the Flipper app
while the bridge is being started, stopped, or interrupted. If that happens,
unplug/replug the device or restart the app/bridge. Use it as a fun prototype,
not as polished production software.

## Features

- Spotify and Apple Music playback control from Flipper Zero.
- Current song, artist, album, and progress display.
- 32x32 pixel-art album cover rendering on the Flipper screen.
- OK play/pause, Left previous, Right next, Up/Down volume.
- Safe bridge lifecycle: the bridge stops when the Flipper app exits.
- Optional macOS watcher that starts the bridge when you open the app on-device.

## Requirements

- Flipper Zero with a recent `flipperzero-firmware` checkout.
- macOS for Spotify / Apple Music automation.
- Python 3 with `pyserial`; the Flipper firmware toolchain Python is preferred.
- Pillow for album-art conversion. Recent Flipper toolchain Python builds
  include it.

## Repository Layout

```text
applications_user/music_remote/
  application.fam
  music_remote.c
  music_remote_10px.png
scripts/
  music_remote_bridge.py
  music_remote_service.sh
  music_remote_watcher.py
  music_remote_watcher_launch_agent.plist
```

## Install Into Flipper Firmware

From this repo:

```sh
FIRMWARE=/path/to/flipperzero-firmware
rsync -a applications_user/music_remote "$FIRMWARE/applications_user/"
rsync -a scripts/music_remote_* "$FIRMWARE/scripts/"
```

Build from the firmware checkout:

```sh
cd "$FIRMWARE"
./fbt fap_music_remote
```

Install the app on a connected Flipper:

```sh
./toolchain/current/bin/python3 scripts/storage.py send \
  -f build/f7-firmware-D/.extapps/music_remote.fap \
  /ext/apps/Tools/music_remote.fap
```

## Run Manually

From the firmware checkout:

```sh
./toolchain/current/bin/python3 scripts/music_remote_bridge.py --install
```

The bridge installs the FAP if requested, starts the Flipper app with RPC
attached, polls Spotify / Apple Music, and sends now-playing state to the
device. Press Back on the Flipper to exit; the bridge should stop and release
the device.

Demo mode, without reading a music app:

```sh
./toolchain/current/bin/python3 scripts/music_remote_bridge.py --no-live --demo --once
```

## Semi-Automatic macOS Watcher

The Flipper cannot start a Mac process by itself. The watcher solves that by
running quietly on the Mac and waiting until it sees `Music Remote` opened on
the Flipper. It then starts the bridge handoff.

Before loading the LaunchAgent, edit
`scripts/music_remote_watcher_launch_agent.plist` and replace
`/path/to/flipperzero-firmware` with your firmware checkout path.

```sh
mkdir -p ~/Library/LaunchAgents
cp scripts/music_remote_watcher_launch_agent.plist \
  ~/Library/LaunchAgents/com.example.musicremotewatcher.plist
launchctl bootstrap "gui/$(id -u)" \
  ~/Library/LaunchAgents/com.example.musicremotewatcher.plist
launchctl enable "gui/$(id -u)/com.example.musicremotewatcher"
```

To unload it:

```sh
launchctl bootout "gui/$(id -u)" \
  ~/Library/LaunchAgents/com.example.musicremotewatcher.plist
```

## Controls

| Button | Action |
| --- | --- |
| OK | Play / pause |
| Left | Previous track |
| Right | Next track |
| Up | Volume up |
| Down | Volume down |
| Back | Exit app |

## Protocol

Host to Flipper:

```text
STATE||playing|track|artist|album|position|duration|liked|shuffle|source
COVER_BEGIN||cover_id|width|height|byte_count
COVER_CHUNK||cover_id|byte_offset|hex_bitmap_data
COVER_END||cover_id
STATUS||message
ERROR||message
```

Flipper to host:

```text
READY||
COMMAND||play_pause
COMMAND||next
COMMAND||previous
COMMAND||volume_up
COMMAND||volume_down
CLOSED||
```

## Notes

- Album art is converted on the Mac into a 32x32 one-bit dithered bitmap.
- Spotify artwork uses the current track artwork URL when available.
- Apple Music artwork is exported locally through AppleScript when available.
- If artwork cannot be read, the Flipper shows a fallback music-note icon.
- The `liked` and `shuffle` fields remain in `STATE` for protocol compatibility,
  but the current UI intentionally exposes only reliable playback controls.
