#!/usr/bin/env python3
import os
import signal
import subprocess
import sys
import time

try:
    from flipper.storage import FlipperStorage
    from flipper.utils.cdc import resolve_port
except ModuleNotFoundError:
    toolchain_python = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "toolchain",
        "current",
        "bin",
        "python3",
    )
    if os.path.exists(toolchain_python) and not os.environ.get("MUSIC_REMOTE_WATCHER_BOOTSTRAPPED"):
        os.environ["MUSIC_REMOTE_WATCHER_BOOTSTRAPPED"] = "1"
        os.environ["PYTHONPATH"] = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "scripts",
        )
        os.execv(toolchain_python, [toolchain_python, *sys.argv])
    raise


APP_NAME = "Music Remote"


class WatcherLog:
    def info(self, message):
        print(f"[music-remote-watcher] {message}", file=sys.stderr, flush=True)

    def error(self, message):
        print(f"[music-remote-watcher] ERROR: {message}", file=sys.stderr, flush=True)


def current_app(port):
    with FlipperStorage(port) as storage:
        storage.send_and_wait_eol("loader info\r")
        response = storage.read.until(storage.CLI_PROMPT).decode("utf-8", errors="replace")
    marker = 'Application "'
    if marker not in response:
        return None
    return response.split(marker, 1)[1].split('"', 1)[0].strip() or None


def run_service(root, logger, should_stop):
    service = os.path.join(root, "scripts", "music_remote_service.sh")
    logger.info("Music Remote is open; starting bridge handoff")
    process = subprocess.Popen(["/bin/sh", service], cwd=root)
    while process.poll() is None:
        if should_stop():
            logger.info("stopping bridge handoff")
            process.terminate()
            try:
                return process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                return process.wait()
        time.sleep(0.2)
    return process.returncode


def main():
    root = os.environ.get(
        "FLIPPER_FIRMWARE_ROOT",
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    interval = float(os.environ.get("MUSIC_REMOTE_WATCH_INTERVAL", "2.0"))
    logger = WatcherLog()
    stop = False

    def stop_handler(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)
    logger.info("watcher started")

    while not stop:
        try:
            port = resolve_port(logger, "auto")
            if not port:
                time.sleep(interval)
                continue
            if current_app(port) == APP_NAME:
                status = run_service(root, logger, lambda: stop)
                logger.info(f"bridge handoff exited with status {status}")
                time.sleep(max(interval, 2.0))
            else:
                time.sleep(interval)
        except Exception as error:
            logger.error(str(error))
            time.sleep(max(interval, 3.0))

    logger.info("watcher stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
