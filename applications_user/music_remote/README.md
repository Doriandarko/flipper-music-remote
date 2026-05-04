# Music Remote App

External Flipper app for controlling Spotify or Apple Music through the
host-side bridge in `scripts/music_remote_bridge.py`.

The app renders current track metadata, progress, and a 32x32 dithered album
cover. It receives state over Flipper RPC App DataExchange and sends button
commands back to the bridge.

## Controls

- OK: play / pause
- Left: previous track
- Right: next track
- Up: volume up
- Down: volume down
- Back: exit

## Build

From a firmware checkout containing this folder under `applications_user/`:

```sh
./fbt fap_music_remote
```

## Install

```sh
./toolchain/current/bin/python3 scripts/storage.py send \
  -f build/f7-firmware-D/.extapps/music_remote.fap \
  /ext/apps/Tools/music_remote.fap
```

## Bridge

Run manually:

```sh
./toolchain/current/bin/python3 scripts/music_remote_bridge.py --install
```

Or use the macOS watcher plist in `scripts/` after replacing
`/path/to/flipperzero-firmware` with your firmware checkout path.

