#!/usr/bin/env python3
import argparse
import hashlib
import io
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

try:
    import serial
    from PIL import Image
except ModuleNotFoundError:
    toolchain_python = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "toolchain",
        "current",
        "bin",
        "python3",
    )
    if os.path.exists(toolchain_python) and not os.environ.get("MUSIC_REMOTE_BRIDGE_BOOTSTRAPPED"):
        os.environ["MUSIC_REMOTE_BRIDGE_BOOTSTRAPPED"] = "1"
        os.execv(toolchain_python, [toolchain_python, *sys.argv])
    raise

from flipper.storage import FlipperStorage, FlipperStorageOperations
from flipper.utils.cdc import resolve_port


APP_PATH = "/ext/apps/Tools/music_remote.fap"
FAP_PATH = "build/f7-firmware-D/.extapps/music_remote.fap"
FLIPPER_PACKET_BYTES = 240
COVER_WIDTH = 32
COVER_HEIGHT = 32
COVER_BYTES = (COVER_WIDTH * COVER_HEIGHT) // 8
COVER_HEX_CHUNK_CHARS = 96

PB_EMPTY = 4
PB_STOP_SESSION = 19
PB_APP_START_REQUEST = 16
PB_APP_EXIT_REQUEST = 47
PB_APP_STATE_RESPONSE = 58
PB_APP_DATA_EXCHANGE_REQUEST = 65

STATUS_OK = 0
STATUS_ERROR_APP_SYSTEM_LOCKED = 17
STATUS_ERROR_APP_NOT_RUNNING = 21
APP_CLOSED = 0
APP_STARTED = 1


class BridgeLog:
    def info(self, message):
        print(f"[music-remote] {message}", file=sys.stderr, flush=True)

    def error(self, message):
        print(f"[music-remote] ERROR: {message}", file=sys.stderr, flush=True)


class BridgeOperationTimeout(Exception):
    pass


def run_with_timeout(seconds, description, callback, *args):
    if not seconds:
        return callback(*args)

    previous_handler = signal.getsignal(signal.SIGALRM)

    def timeout_handler(_signum, _frame):
        raise BridgeOperationTimeout(f"{description} timed out after {seconds:.0f}s")

    signal.signal(signal.SIGALRM, timeout_handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return callback(*args)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)


def encode_varint(value):
    data = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            data.append(byte | 0x80)
        else:
            data.append(byte)
            return bytes(data)


def decode_varint(data, offset=0):
    shift = 0
    value = 0
    while offset < len(data):
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, offset
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")
    return None, offset


def field_varint(number, value):
    return encode_varint((number << 3) | 0) + encode_varint(value)


def field_bytes(number, value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return encode_varint((number << 3) | 2) + encode_varint(len(value)) + value


def encode_delimited(message):
    return encode_varint(len(message)) + message


def encode_start_request(app_path, args):
    return field_bytes(1, app_path) + field_bytes(2, args)


def encode_data_exchange(payload):
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return field_bytes(1, payload)


def encode_main(command_id, content_tag, content=b"", command_status=None):
    message = bytearray()
    if command_id:
        message.extend(field_varint(1, command_id))
    if command_status is not None:
        message.extend(field_varint(2, command_status))
    message.extend(field_bytes(content_tag, content))
    return encode_delimited(bytes(message))


def parse_fields(payload):
    fields = []
    offset = 0
    while offset < len(payload):
        key, offset = decode_varint(payload, offset)
        if key is None:
            break
        number = key >> 3
        wire_type = key & 0x07
        if wire_type == 0:
            value, offset = decode_varint(payload, offset)
            if value is None:
                break
            fields.append((number, wire_type, value))
        elif wire_type == 2:
            length, offset = decode_varint(payload, offset)
            if length is None or offset + length > len(payload):
                break
            fields.append((number, wire_type, payload[offset : offset + length]))
            offset += length
        else:
            raise ValueError(f"unsupported protobuf wire type {wire_type}")
    return fields


def decode_main(payload):
    decoded = {"command_id": 0, "command_status": STATUS_OK, "content_tag": None, "content": b""}
    for number, wire_type, value in parse_fields(payload):
        if number == 1 and wire_type == 0:
            decoded["command_id"] = value
        elif number == 2 and wire_type == 0:
            decoded["command_status"] = value
        elif wire_type == 2:
            decoded["content_tag"] = number
            decoded["content"] = value
    return decoded


def decode_data_exchange(content):
    for number, wire_type, value in parse_fields(content):
        if number == 1 and wire_type == 2:
            return value.decode("utf-8", errors="replace")
    return ""


def decode_app_state(content):
    for number, wire_type, value in parse_fields(content):
        if number == 1 and wire_type == 0:
            return value
    return 0


class RpcDecoder:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data):
        self.buffer.extend(data)
        messages = []
        while self.buffer:
            length, offset = decode_varint(self.buffer, 0)
            if length is None or len(self.buffer) < offset + length:
                break
            payload = bytes(self.buffer[offset : offset + length])
            del self.buffer[: offset + length]
            messages.append(decode_main(payload))
        return messages


class RpcClient:
    def __init__(self, port):
        self.port = port
        self.serial = None
        self.decoder = RpcDecoder()
        self.command_id = 1

    def connect(self):
        self.serial = serial.Serial(self.port, 115200, timeout=0)
        time.sleep(0.5)
        self.serial.reset_input_buffer()
        self.serial.write(b"\r")
        deadline = time.monotonic() + 2
        prompt = bytearray()
        while time.monotonic() < deadline and b">: " not in prompt:
            prompt.extend(self.serial.read(256))
            time.sleep(0.02)
        self.serial.write(b"start_rpc_session\r")
        time.sleep(0.2)
        self.serial.reset_input_buffer()

    def close(self):
        if self.serial:
            self.serial.close()

    def next_command_id(self):
        command_id = self.command_id
        self.command_id += 1
        return command_id

    def send_start_app(self, app_path):
        command_id = self.next_command_id()
        self.serial.write(encode_main(command_id, PB_APP_START_REQUEST, encode_start_request(app_path, "RPC")))
        return command_id

    def send_data(self, packet):
        command_id = self.next_command_id()
        self.serial.write(encode_main(command_id, PB_APP_DATA_EXCHANGE_REQUEST, encode_data_exchange(packet)))
        return command_id

    def send_app_exit(self):
        self.serial.write(encode_main(self.next_command_id(), PB_APP_EXIT_REQUEST))

    def send_stop_session(self):
        self.serial.write(encode_main(self.next_command_id(), PB_STOP_SESSION))

    def read_messages(self):
        return self.decoder.feed(self.serial.read(4096))


def close_current_app(port, logger):
    with FlipperStorage(port) as storage:
        logger.info("Closing current app, if any")
        for _ in range(10):
            storage.send_and_wait_eol("loader close\r")
            result = storage.read.until(storage.CLI_EOL)
            if b"was closed" in result:
                storage.read.until(storage.CLI_EOL)
                time.sleep(0.2)
            elif result.startswith(b"No application"):
                storage.read.until(storage.CLI_EOL)
                return
            else:
                return


def recover_cli(port, logger):
    logger.info("Recovering serial CLI")
    with serial.Serial(port, 115200, timeout=0, write_timeout=0.1) as serial_port:
        def write_recovery(payload):
            try:
                serial_port.write(payload)
            except serial.SerialTimeoutException:
                logger.error("Timed out while writing serial recovery bytes")

        write_recovery(encode_main(1, PB_APP_EXIT_REQUEST))
        time.sleep(0.3)
        write_recovery(encode_main(2, PB_STOP_SESSION))
        time.sleep(0.3)
        write_recovery(b"\x03\r")
        time.sleep(0.2)
        serial_port.reset_input_buffer()
        write_recovery(b"loader close\r")
        time.sleep(0.4)
        write_recovery(b"\r")
        time.sleep(0.2)


def install_app(port, local_path, target_path, logger):
    if not os.path.exists(local_path):
        raise FileNotFoundError(f"{local_path} does not exist; run ./fbt fap_music_remote first")
    with FlipperStorage(port) as storage:
        logger.info(f"Installing {local_path} to {target_path}")
        FlipperStorageOperations(storage).recursive_send(target_path, local_path, False)


def run_osascript(script):
    result = subprocess.run(["osascript", "-e", script], text=True, capture_output=True, timeout=4)
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def escape_field(text):
    text = "" if text is None else str(text)
    replacements = {"|": "/", "\r": " ", "\n": " ", "\t": " "}
    for source, target in replacements.items():
        text = text.replace(source, target)
    return "".join(char if 32 <= ord(char) <= 126 else "?" for char in text).strip()[:72]


def cover_id_for(source, track, artist, album):
    identity = f"{source}|{track}|{artist}|{album}".encode("utf-8", errors="replace")
    return hashlib.sha1(identity).hexdigest()[:12]


def app_running(app_name):
    script = f'tell application "System Events" to (name of processes) contains "{app_name}"'
    return run_osascript(script).lower() == "true"


def music_state_for(app_name):
    if not app_running(app_name):
        return None
    script = f'''
tell application "{app_name}"
    if player state is stopped then
        return "0||||0|0|0|0|{app_name}"
    end if
    set isPlaying to "0"
    if player state is playing then set isPlaying to "1"
    set trackName to name of current track
    set artistName to artist of current track
    set albumName to album of current track
    set pos to player position as integer
    set dur to 0
    try
        set dur to duration of current track as integer
    end try
    return isPlaying & "|" & trackName & "|" & artistName & "|" & albumName & "|" & pos & "|" & dur & "|0|0|{app_name}"
end tell
'''
    output = run_osascript(script)
    if not output:
        return None
    fields = output.split("|")
    while len(fields) < 9:
        fields.append("")
    fields = [escape_field(field) for field in fields[:9]]
    return "STATE||" + "|".join(fields)


def parse_state_fields(state):
    if not state.startswith("STATE||"):
        return None
    fields = state[len("STATE||") :].split("|")
    while len(fields) < 9:
        fields.append("")
    return {
        "playing": fields[0],
        "track": fields[1],
        "artist": fields[2],
        "album": fields[3],
        "position": fields[4],
        "duration": fields[5],
        "source": fields[8],
    }


def spotify_artwork_bytes():
    url = run_osascript('tell application "Spotify" to artwork url of current track')
    if not url.startswith(("http://", "https://")):
        return None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "MusicRemote/1.0"})
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read(2 * 1024 * 1024)
    except Exception:
        return None


def music_artwork_bytes():
    fd, path = tempfile.mkstemp(prefix="music_remote_art_", suffix=".art")
    os.close(fd)
    try:
        script = f'''
set outputPath to POSIX file "{path}"
tell application "Music"
    if player state is stopped then return ""
    try
        set artworkData to raw data of artwork 1 of current track
        set fileRef to open for access outputPath with write permission
        set eof fileRef to 0
        write artworkData to fileRef
        close access fileRef
        return "ok"
    on error
        try
            close access outputPath
        end try
        return ""
    end try
end tell
'''
        if run_osascript(script) != "ok":
            return None
        with open(path, "rb") as handle:
            data = handle.read()
        return data or None
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def artwork_bytes_for(source):
    if source == "Spotify":
        return spotify_artwork_bytes()
    if source == "Music":
        return music_artwork_bytes()
    return None


def cover_bytes_from_image(image_bytes):
    if not image_bytes:
        return None
    try:
        image = Image.open(io.BytesIO(image_bytes))
        image = image.convert("RGB")
        width, height = image.size
        side = min(width, height)
        left = (width - side) // 2
        top = (height - side) // 2
        image = image.crop((left, top, left + side, top + side))
        image = image.resize((COVER_WIDTH, COVER_HEIGHT), Image.Resampling.LANCZOS)
        image = image.convert("L")
        image = image.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
    except Exception:
        return None

    packed = bytearray()
    pixels = image.load()
    for y in range(COVER_HEIGHT):
        for byte_x in range(0, COVER_WIDTH, 8):
            value = 0
            for bit in range(8):
                x = byte_x + bit
                if pixels[x, y] == 0:
                    value |= 1 << bit
            packed.append(value)
    return bytes(packed)


def cover_packets_for_state(state, cover_cache):
    fields = parse_state_fields(state)
    if not fields or not fields["track"] or not fields["source"]:
        return None, []

    cover_id = cover_id_for(fields["source"], fields["track"], fields["artist"], fields["album"])
    if cover_id not in cover_cache:
        cover_cache[cover_id] = cover_bytes_from_image(artwork_bytes_for(fields["source"]))

    cover_bytes = cover_cache.get(cover_id)
    if not cover_bytes or len(cover_bytes) != COVER_BYTES:
        return cover_id, []

    hex_data = cover_bytes.hex()
    packets = [f"COVER_BEGIN||{cover_id}|{COVER_WIDTH}|{COVER_HEIGHT}|{COVER_BYTES}"]
    for hex_offset in range(0, len(hex_data), COVER_HEX_CHUNK_CHARS):
        byte_offset = hex_offset // 2
        chunk = hex_data[hex_offset : hex_offset + COVER_HEX_CHUNK_CHARS]
        packets.append(f"COVER_CHUNK||{cover_id}|{byte_offset}|{chunk}")
    packets.append(f"COVER_END||{cover_id}")
    return cover_id, packets


def demo_cover_packets():
    cover_id = "demo00000001"
    data = bytearray()
    for y in range(COVER_HEIGHT):
        for byte_x in range(0, COVER_WIDTH, 8):
            value = 0
            for bit in range(8):
                x = byte_x + bit
                border = x in (0, 31) or y in (0, 31)
                diagonal = ((x + y) // 4) % 2 == 0
                center = 9 <= x <= 22 and 9 <= y <= 22 and ((x // 2 + y // 2) % 2 == 0)
                if border or diagonal or center:
                    value |= 1 << bit
            data.append(value)
    hex_data = bytes(data).hex()
    packets = [f"COVER_BEGIN||{cover_id}|{COVER_WIDTH}|{COVER_HEIGHT}|{COVER_BYTES}"]
    for hex_offset in range(0, len(hex_data), COVER_HEX_CHUNK_CHARS):
        packets.append(f"COVER_CHUNK||{cover_id}|{hex_offset // 2}|{hex_data[hex_offset:hex_offset + COVER_HEX_CHUNK_CHARS]}")
    packets.append(f"COVER_END||{cover_id}")
    return packets


def current_music_state():
    spotify = music_state_for("Spotify")
    music = music_state_for("Music")
    if spotify and spotify.startswith("STATE||1|"):
        return spotify
    if music and music.startswith("STATE||1|"):
        return music
    if spotify:
        return spotify
    if music:
        return music
    return "STATUS||Waiting for music"


def active_app_name():
    state = current_music_state()
    if state.startswith("STATE||"):
        fields = state.split("|")
        if len(fields) >= 11 and fields[10]:
            return fields[10]
    if app_running("Spotify"):
        return "Spotify"
    return "Music"


def run_music_command(command):
    app_name = active_app_name()
    if command == "play_pause":
        script = f'tell application "{app_name}" to playpause'
    elif command == "next":
        script = f'tell application "{app_name}" to next track'
    elif command == "previous":
        script = f'tell application "{app_name}" to previous track'
    elif command == "volume_up":
        script = f'tell application "{app_name}" to set sound volume to ((sound volume + 8) as integer)'
    elif command == "volume_down":
        script = f'tell application "{app_name}" to set sound volume to ((sound volume - 8) as integer)'
    else:
        return
    run_osascript(script)


def split_packet(packet):
    parts = packet.split("|", 2)
    while len(parts) < 3:
        parts.append("")
    return parts[0], parts[1], parts[2]


def handle_device_message(message):
    tag = message["content_tag"]
    if tag == PB_EMPTY:
        if message["command_status"] == STATUS_ERROR_APP_NOT_RUNNING:
            return "not_running"
        if message["command_status"] == STATUS_ERROR_APP_SYSTEM_LOCKED:
            return "system_locked"
    elif tag == PB_APP_STATE_RESPONSE:
        state = decode_app_state(message["content"])
        if state == APP_STARTED:
            print("[device] app started", file=sys.stderr)
            return "ready"
        if state == APP_CLOSED:
            print("[device] app closed", file=sys.stderr)
            return "not_running"
    elif tag == PB_APP_DATA_EXCHANGE_REQUEST:
        packet = decode_data_exchange(message["content"])
        print(packet)
        packet_type, _, text = split_packet(packet)
        if packet_type == "READY":
            return "ready"
        if packet_type == "CLOSED":
            return "closed"
        if packet_type == "COMMAND":
            run_music_command(text)
            return "command"
    return None


def run_bridge(args):
    logger = BridgeLog()
    port = resolve_port(logger, args.port)
    if not port:
        return 2

    def stop_signal_handler(_signum, _frame):
        raise KeyboardInterrupt

    previous_sigint = signal.getsignal(signal.SIGINT)
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, stop_signal_handler)
    signal.signal(signal.SIGTERM, stop_signal_handler)
    client = None

    try:
        run_with_timeout(args.setup_timeout, "Serial CLI recovery", recover_cli, port, logger)
        if args.install:
            run_with_timeout(args.setup_timeout, "App install", install_app, port, args.fap, args.target, logger)
        run_with_timeout(args.setup_timeout, "App close", close_current_app, port, logger)
        client = RpcClient(port)
        run_with_timeout(args.setup_timeout, "RPC connect", client.connect)
        client.send_start_app(args.target)
        last_start_attempt = time.monotonic()
        logger.info("Bridge is running")
    except KeyboardInterrupt:
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)
        return 0
    except BridgeOperationTimeout as error:
        logger.error(str(error))
        if client:
            client.close()
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)
        return 2

    demo_packets = [
        "STATE||1|Save Your Tears|The Weeknd|This Is The Weeknd|72|215|0|0|Demo",
        *demo_cover_packets(),
    ] if args.demo else []

    bridge_status = 0
    device_ready = False
    restart_requested = False
    stop_requested = False
    last_poll = 0
    last_state = ""
    last_cover_id = ""
    cover_cache = {}
    last_demo_send = 0
    stdin_closed = False
    started_at = time.monotonic()

    try:
        while True:
            for message in client.read_messages():
                device_state = handle_device_message(message)
                if device_state == "ready":
                    device_ready = True
                    restart_requested = False
                elif device_state == "not_running":
                    if device_ready:
                        logger.info("Music Remote app closed; stopping bridge")
                        stop_requested = True
                        break
                    restart_requested = True
                elif device_state == "closed":
                    logger.info("Music Remote app closed; stopping bridge")
                    stop_requested = True
                    break
                elif device_state == "system_locked":
                    bridge_status = 3
                    break
                elif device_state == "command":
                    last_state = ""

            if bridge_status or stop_requested:
                break

            if restart_requested and not device_ready and time.monotonic() - last_start_attempt >= 1.5:
                client.send_start_app(args.target)
                last_start_attempt = time.monotonic()

            if device_ready and demo_packets and time.monotonic() - last_demo_send > 1.0:
                packet = demo_packets.pop(0)
                client.send_data(packet)
                last_demo_send = time.monotonic()
                if args.once and not demo_packets:
                    time.sleep(2)
                    break

            if device_ready and args.live and time.monotonic() - last_poll >= args.poll_interval:
                state = current_music_state()
                if state != last_state:
                    client.send_data(state[:FLIPPER_PACKET_BYTES])
                    cover_id, cover_packets = cover_packets_for_state(state, cover_cache)
                    if cover_id and cover_id != last_cover_id:
                        for packet in cover_packets:
                            client.send_data(packet[:FLIPPER_PACKET_BYTES])
                        last_cover_id = cover_id
                    last_state = state
                last_poll = time.monotonic()

            if not stdin_closed:
                readable, _, _ = select.select([sys.stdin], [], [], 0.05)
                if readable:
                    line = sys.stdin.readline()
                    if line == "":
                        stdin_closed = True
                    elif device_ready:
                        client.send_data(line.strip())
            else:
                time.sleep(0.05)

            if args.duration and time.monotonic() - started_at >= args.duration:
                break
    except KeyboardInterrupt:
        pass
    finally:
        logger.info("Closing Music Remote")
        try:
            try:
                client.send_app_exit()
                time.sleep(0.2)
                client.send_stop_session()
                time.sleep(0.2)
            except (KeyboardInterrupt, serial.SerialException) as error:
                logger.error(f"Serial close failed: {error}")
        finally:
            client.close()
            signal.signal(signal.SIGINT, previous_sigint)
            signal.signal(signal.SIGTERM, previous_sigterm)
    return bridge_status


def main():
    parser = argparse.ArgumentParser(description="Control Spotify or Apple Music from Flipper Zero")
    parser.add_argument("--port", default="auto")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--fap", default=FAP_PATH)
    parser.add_argument("--target", default=APP_PATH)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.set_defaults(live=True)
    parser.add_argument("--live", dest="live", action="store_true")
    parser.add_argument("--no-live", dest="live", action="store_false")
    parser.add_argument("--poll-interval", type=float, default=1.0)
    parser.add_argument("--duration", type=float, default=0)
    parser.add_argument("--setup-timeout", type=float, default=20)
    raise SystemExit(run_bridge(parser.parse_args()))


if __name__ == "__main__":
    main()
