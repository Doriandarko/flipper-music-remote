# Host Scripts

These scripts run from a `flipperzero-firmware` checkout after copying this
repo's `applications_user/music_remote/` and `scripts/music_remote_*` files into
that checkout.

- `music_remote_bridge.py` installs and launches the FAP, polls Spotify or
  Apple Music, converts album art, streams now-playing state to the Flipper, and
  handles playback commands.
- `music_remote_service.sh` runs the bridge until the Flipper app exits.
- `music_remote_watcher.py` watches for a manual `Music Remote` launch on the
  Flipper and starts the bridge handoff only then.
- `music_remote_watcher_launch_agent.plist` is a macOS LaunchAgent template for
  the passive watcher.

The LaunchAgent plist uses `/path/to/flipperzero-firmware` as a placeholder.
Replace that with your firmware checkout path before loading it.

