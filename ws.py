"""
WS2812B LED Controller via SPI Interface
Provides an HTTP web server for controlling RGB LED strips

API Endpoints:
    GET /             - Web control interface
    GET /update       - Update all LED colours (query params: r, g, b [0-255], all optional)
    GET /update_led   - Update individual LED (query params: index [required], r, g, b)
    GET /health       - Health check and system status
    GET /api/docs     - API documentation

Example API calls:
    /update?r=255&g=0&b=0           # Set all LEDs to red
    /update_led?index=0&r=255&g=0&b=0  # Set first LED to red
    /health                          # Get system status
"""
import errno
import http.server
import json
import math
import os
import platform
import signal
import socket
import socketserver
import sys
import threading
import time
import traceback
import urllib.parse

# Configuration Constants
PORT = 8080                # HTTP server port (ports below 1024 need root)
BIND_ADDRESS = ""          # "" = all IPv4 interfaces, or e.g. "192.168.1.50" to serve on one interface only
NUM_LEDS = 16              # Number of LEDs in the strip (max 444 unless the spidev buffer is enlarged)
DEFAULT_BRIGHTNESS = 64    # Startup colour: white at this level (0-255)
RING_SPEED = 0.03          # Delay between LEDs in startup animation (seconds)
SPI_BUS = 0                # SPI device is /dev/spidev<SPI_BUS>.<SPI_DEVICE>
SPI_DEVICE = 0
SPI_SPEED_HZ = 2400000     # The 3-bit encoding below only works at ~2.2-2.8 MHz
CLEAR_ON_EXIT = False      # Turn the LEDs off when the server stops
ALLOW_CROSS_SITE = False   # Let pages on other hosts (e.g. your own dashboard) change the LEDs and read replies

# === LED State ===
# All of this is shared between request threads and protected by `lock`
lock = threading.Lock()
pixels = [(DEFAULT_BRIGHTNESS,) * 3] * NUM_LEDS     # What the strip is currently showing, one (r, g, b) per LED
last_color = (DEFAULT_BRIGHTNESS,) * 3              # Last whole-strip colour; fills in channels missing from /update
update_count = 0                                    # Successful LED updates
last_error = None                                   # Message from the most recent failed SPI write, if any

spi = None                                          # Opened in init_spi()
stop_requested = False                              # Set by SIGTERM / SIGHUP
server_start_time = time.monotonic()                # Monotonic, so NTP clock steps don't distort uptime

# === WS2812B Encoding ===
# WS2812B timing is approximated with SPI bits at SPI_SPEED_HZ (2.4 MHz -> 417 ns per SPI bit):
#   data 0 -> 100 (417 ns high, 833 ns low)
#   data 1 -> 110 (833 ns high, 417 ns low)
# Each colour byte therefore expands to exactly 24 SPI bits, i.e. 3 bytes.
BIT_0 = 0b100
BIT_1 = 0b110


def _expand_byte(value):
    """Encode one colour byte as the 3 SPI bytes that represent it on the wire."""
    bits = 0
    for i in range(7, -1, -1):
        bits = (bits << 3) | (BIT_1 if (value >> i) & 1 else BIT_0)
    return bits.to_bytes(3, "big")


# Pre-computed table for all possible byte values, so encoding is just a join
LOOKUP = [_expand_byte(value) for value in range(256)]

FRAME_PREFIX = bytes(3)  # Short low lead-in so the first data bit starts cleanly
# Trailing low period of >= 300 us latches the frame (WS2812B-V5 needs >= 280 us, older parts >= 50 us).
# At least 84 bytes keeps even a 1-LED frame >= 96 bytes, so Raspberry Pi SPI uses its gap-free DMA mode.
FRAME_RESET = bytes(max(84, math.ceil(300e-6 * SPI_SPEED_HZ / 8)))

XFER2_MAX_BYTES = 4096    # py-spidev's xfer2 refuses anything longer
XFER3_MAX_BYTES = 65535   # py-spidev's xfer3 splits anything longer into separate transfers


def encode_frame(rgb_data):
    """
    Encode RGB data for WS2812B LEDs into the SPI byte stream for one frame.

    WS2812B expects data in GRB order (not RGB).

    Args:
        rgb_data: List of (r, g, b) tuples, one per LED

    Returns:
        bytes ready to send via SPI, including lead-in and latch padding
    """
    return FRAME_PREFIX + b"".join(LOOKUP[c] for r, g, b in rgb_data for c in (g, r, b)) + FRAME_RESET


def frame_size(num_leds):
    """Number of SPI bytes in one frame for a strip of num_leds LEDs."""
    return len(FRAME_PREFIX) + 9 * num_leds + len(FRAME_RESET)


# === SPI Setup ===
def spidev_buffer_size():
    """Largest single SPI transfer the kernel spidev driver allows (the spidev.bufsiz module parameter)."""
    try:
        with open("/sys/module/spidev/parameters/bufsiz") as f:
            return int(f.read())
    except (OSError, ValueError):
        return 4096  # Kernel default


def init_spi():
    """Open and configure the SPI device. Exits with a helpful message on failure."""
    global spi
    try:
        import spidev
    except ImportError:
        print("✗ The 'spidev' Python module is not installed.")
        print("  Raspberry Pi OS: sudo apt install python3-spidev")
        print("  Other systems:   pip install spidev  (Buildroot: enable BR2_PACKAGE_PYTHON_SPIDEV)")
        sys.exit(1)

    device = f"/dev/spidev{SPI_BUS}.{SPI_DEVICE}"
    try:
        spi = spidev.SpiDev()
        spi.open(SPI_BUS, SPI_DEVICE)
        spi.max_speed_hz = SPI_SPEED_HZ
    except OSError as e:
        print(f"✗ Failed to initialise SPI on {device}: {e}")
        print("  Make sure SPI is enabled and you have the necessary permissions.")
        sys.exit(1)

    # The encoding assumes MSB-first, 8-bit words; don't inherit whatever the device's last user set
    for attr, value in (("lsbfirst", False), ("bits_per_word", 8)):
        try:
            setattr(spi, attr, value)
        except OSError:
            pass  # Controller doesn't support changing it; its default is fine

    # A frame must go out as one transfer: splitting it can leave a gap long enough to latch mid-frame
    has_xfer3 = hasattr(spi, "xfer3")
    bufsiz = spidev_buffer_size()
    limit = min(bufsiz, XFER3_MAX_BYTES if has_xfer3 else XFER2_MAX_BYTES)
    if frame_size(NUM_LEDS) > limit:
        max_leds = (limit - len(FRAME_PREFIX) - len(FRAME_RESET)) // 9
        print(f"✗ NUM_LEDS = {NUM_LEDS} needs {frame_size(NUM_LEDS)}-byte SPI frames, "
              f"but the limit is {limit} bytes (max {max_leds} LEDs).")
        if limit == XFER3_MAX_BYTES:
            print("  That is the most py-spidev can send in one transfer.")
        elif not has_xfer3 and limit == XFER2_MAX_BYTES:
            print("  This py-spidev is too old for longer frames (no xfer3): upgrade the spidev module.")
            if bufsiz < frame_size(NUM_LEDS):
                print("  Then also raise the kernel limit, e.g. add spidev.bufsiz=65536 to the kernel command line.")
        else:
            print("  Raise the kernel limit, e.g. add spidev.bufsiz=65536 to the kernel command line.")
        spi.close()
        sys.exit(1)

    print("✓ SPI initialised successfully")


def say(*args):
    """print() that keeps quiet instead of crashing once stdout's reader (a pipe or the terminal) has gone away."""
    try:
        print(*args)
    except OSError:
        # Point stdout at /dev/null so later prints and the exit-time flush succeed
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass


def close_spi(clear=None):
    """Release the SPI device, first blanking the strip if asked (default: CLEAR_ON_EXIT)."""
    global spi
    if spi is None:
        return
    if clear is None:
        clear = CLEAR_ON_EXIT
    # Let any in-flight request finish its frame first, but don't hang shutdown on it
    locked = lock.acquire(timeout=2)
    try:
        if clear:
            try:
                write_frame([(0, 0, 0)] * NUM_LEDS)
            except Exception as e:
                say(f"✗ Could not turn off LEDs: {e}")
        try:
            spi.close()
        except Exception as e:
            say(f"✗ Error closing SPI: {e}")
        else:
            say("✓ SPI connection closed")
    finally:
        spi = None
        if locked:
            lock.release()


# === LED Output ===
def write_frame(rgb_data):
    """
    Send one full frame to the strip. Caller must hold `lock`.
    Raises on SPI failure.
    """
    data = encode_frame(rgb_data)
    # xfer2/xfer3 send our SPI speed with every transfer, so another program opening the same
    # device can't change the timing under us (a plain write() would use the device's shared speed)
    if len(data) <= XFER2_MAX_BYTES:
        spi.xfer2(list(data))
    else:
        spi.xfer3(data)
    time.sleep(0.001)  # Extra latch margin on top of FRAME_RESET


def _apply(new_pixels):
    """Send a frame and, only if that succeeds, commit it as the current state. Caller must hold `lock`."""
    global pixels, update_count, last_error
    try:
        write_frame(new_pixels)
    except Exception as e:
        last_error = str(e)
        raise
    pixels = new_pixels
    update_count += 1
    last_error = None


def fill(r=None, g=None, b=None):
    """
    Set every LED to one colour.
    Thread-safe: the state update and SPI write happen under one lock acquisition.

    Args:
        r, g, b: Channel values (0-255); None keeps that channel from the last whole-strip colour

    Returns:
        The (r, g, b) colour applied. Raises on SPI failure.
    """
    global last_color
    with lock:
        color = tuple(prev if c is None else c for c, prev in zip((r, g, b), last_color))
        _apply([color] * NUM_LEDS)
        last_color = color
        return color


def set_led(index, r=None, g=None, b=None):
    """
    Set a single LED.
    Thread-safe: the state update and SPI write happen under one lock acquisition.

    Args:
        index: LED index (0 to NUM_LEDS-1)
        r, g, b: Channel values (0-255); None keeps that LED's current value for the channel

    Returns:
        The (r, g, b) colour applied. Raises on SPI failure.
    """
    with lock:
        color = tuple(prev if c is None else c for c, prev in zip((r, g, b), pixels[index]))
        new_pixels = list(pixels)
        new_pixels[index] = color
        _apply(new_pixels)
        return color


def snapshot():
    """Consistent copy of the shared LED state: (pixels, last_color, update_count, last_error)."""
    with lock:
        return list(pixels), last_color, update_count, last_error


def run_ring_animation(num_leds, brightness=64, delay=0.05):
    """
    Startup animation: light up each LED sequentially in a ring pattern.

    Args:
        num_leds: Number of LEDs to animate
        brightness: Brightness level (0-255)
        delay: Delay between each LED step in seconds
    """
    for i in range(num_leds):
        if stop_requested:
            return
        # All LEDs off except one white pixel
        frame = [(0, 0, 0)] * num_leds
        frame[i] = (brightness, brightness, brightness)
        with lock:
            write_frame(frame)
        time.sleep(delay)


# === System Stats Helpers (native Python only) ===
def format_duration(seconds, include_seconds=True):
    """Format a number of seconds as e.g. '5h 23m 7s'."""
    seconds = int(seconds)
    text = f"{seconds // 3600}h {seconds % 3600 // 60}m"
    return f"{text} {seconds % 60}s" if include_seconds else text


def get_memory_info():
    """Get basic memory info from /proc/meminfo (Linux only). Returns None if unavailable."""
    info = {}
    try:
        with open('/proc/meminfo') as f:
            for line in f:
                key, _, value = line.partition(':')
                fields = value.split()
                if fields:
                    info[key.strip()] = int(fields[0])  # Values are in kB
    except (OSError, ValueError):
        return None

    total = info.get('MemTotal', 0)
    if total <= 0:
        return None
    # MemAvailable only exists on kernels >= 3.14; estimate it on older ones
    available = info.get('MemAvailable',
                         info.get('MemFree', 0) + info.get('Buffers', 0) + info.get('Cached', 0))
    return {
        "total_mb": round(total / 1024, 1),
        "available_mb": round(available / 1024, 1),
        "used_percent": round((total - available) / total * 100, 1),
    }


def get_system_uptime():
    """Get system uptime (Linux only). Returns None if unavailable."""
    try:
        with open('/proc/uptime') as f:
            return format_duration(float(f.read().split()[0]), include_seconds=False)
    except (OSError, ValueError, IndexError):
        return None


def get_load_average():
    """Get system load average (Unix only). Returns None if unavailable."""
    try:
        return os.getloadavg()
    except (AttributeError, OSError):
        return None


def get_cpu_temp():
    """Get CPU temperature in °C (Raspberry Pi & compatible). Returns None if unavailable."""
    try:
        with open('/sys/class/thermal/thermal_zone0/temp') as f:
            return round(float(f.read().strip()) / 1000.0, 1)
    except (OSError, ValueError):
        return None


def get_system_stats():
    """Collect whichever platform stats are available on this system."""
    stats = {
        "platform": platform.system(),
        "platform_release": platform.release(),
        "python_version": platform.python_version(),
        "cpu_count": os.cpu_count() or "unknown",
    }
    memory = get_memory_info()
    if memory is not None:
        stats["memory"] = memory
    load_avg = get_load_average()
    if load_avg is not None:
        stats["load_average"] = [round(x, 2) for x in load_avg]
    cpu_temp = get_cpu_temp()
    if cpu_temp is not None:
        stats["cpu_temp_c"] = cpu_temp
    system_uptime = get_system_uptime()
    if system_uptime is not None:
        stats["system_uptime"] = system_uptime
    return stats


def get_local_ip():
    """Best-effort LAN address of this device, for the startup banner."""
    # The address of the interface that routes to the internet (UDP connect sends nothing)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        pass  # No default route, e.g. a board reached only over USB or a direct cable

    # Otherwise the first interface that has an address (Linux only)
    try:
        import fcntl
        import struct
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for _, ifname in socket.if_nameindex():
                if ifname == "lo":
                    continue
                ifreq = struct.pack('256s', ifname.encode()[:15])
                try:
                    flags = struct.unpack_from('H', fcntl.ioctl(s.fileno(), 0x8913, ifreq), 16)[0]  # SIOCGIFFLAGS
                    if flags & 0x41 != 0x41:  # Not IFF_UP | IFF_RUNNING: down or unplugged
                        continue
                    return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, ifreq)[20:24])  # SIOCGIFADDR
                except OSError:
                    pass  # Interface has no IPv4 address
    except (ImportError, OSError):
        pass  # fcntl is Unix-only

    return "localhost"


# === Web Pages ===
# Plain strings (not f-strings) so CSS/JS braces stay single; __PLACEHOLDERS__ are filled in at render time.
INDEX_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <title>WS2812B LED Controller</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="icon" href="data:,">
    <script>
        // Apply the theme before first paint so dark-mode users don't see a light flash
        (function () {
            var saved = document.cookie.match(/(?:^|;\\s*)theme=(dark|light)(?:;|$)/);
            var dark = saved ? saved[1] === 'dark'
                             : !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
            if (dark) document.documentElement.classList.add('dark-mode');
        })();
    </script>
    <style>
        /* Solarized Light Theme */
        :root {
            --base03: #002b36;
            --base02: #073642;
            --base01: #586e75;
            --base00: #657b83;
            --base0: #839496;
            --base1: #93a1a1;
            --base2: #eee8d5;
            --base3: #fdf6e3;
            --yellow: #b58900;
            --orange: #cb4b16;
            --red: #dc322f;
            --magenta: #d33682;
            --violet: #6c71c4;
            --blue: #268bd2;
            --cyan: #2aa198;
            --green: #859900;
            color-scheme: light;
        }

        [hidden] {
            display: none !important;
        }

        body {
            font-family: sans-serif;
            padding: 20px;
            max-width: 600px;
            margin: 0 auto;
            background-color: var(--base3);
            color: var(--base01);
            transition: background-color 0.3s, color 0.3s;
        }

        /* Dark mode */
        html.dark-mode {
            color-scheme: dark;
        }

        html.dark-mode body {
            background-color: var(--base03);
            color: var(--base0);
        }

        h1 {
            color: var(--blue);
        }

        label {
            display: block;
            margin-top: 15px;
            font-weight: 500;
        }

        .slider {
            width: calc(100% - 80px);
            margin-right: 10px;
        }

        .value-input {
            width: 60px;
            padding: 4px 8px;
            border: 1px solid var(--base1);
            background-color: var(--base2);
            color: var(--base02);
            border-radius: 3px;
            font-size: 14px;
        }

        html.dark-mode .value-input {
            background-color: var(--base02);
            color: var(--base1);
            border-color: var(--base01);
        }

        .slider-container {
            display: flex;
            align-items: center;
            margin-top: 5px;
        }

        /* White shows the brightest channel, dimmed while R, G and B differ */
        .control.mixed .slider-container {
            opacity: 0.5;
        }

        .header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 20px;
        }

        .links {
            font-size: 0.9em;
        }

        .links a {
            margin-left: 10px;
            color: var(--blue);
            text-decoration: none;
            white-space: nowrap;
        }

        .links a:hover {
            text-decoration: underline;
            color: var(--cyan);
        }

        .status {
            background: var(--base2);
            color: var(--base02);
            padding: 10px;
            margin: 15px 0;
            border-radius: 5px;
            font-size: 0.9em;
            border-left: 4px solid var(--blue);
            display: flex;
            align-items: center;
            gap: 15px;
        }

        html.dark-mode .status {
            background: var(--base02);
            color: var(--base1);
        }

        .color-preview {
            width: 40px;
            height: 40px;
            border-radius: 4px;
            border: 2px solid var(--base1);
            flex-shrink: 0;
        }

        html.dark-mode .color-preview {
            border-color: var(--base01);
        }

        .hex-button {
            background: none;
            border: none;
            padding: 0;
            color: inherit;
            font: inherit;
            cursor: pointer;
        }

        .hex-input {
            width: 80px;
            padding: 2px 4px;
            font-family: monospace;
        }

        .sync-status {
            margin-top: 4px;
            padding-left: 6px;
            border-left: 3px solid var(--orange);
        }

        .sync-status:empty {
            display: none;
        }

        .footer {
            margin-top: 30px;
            padding-top: 15px;
            border-top: 1px solid var(--base1);
            font-size: 0.85em;
            display: flex;
            justify-content: space-between;
            align-items: center;
            color: var(--base01);
        }

        html.dark-mode .footer {
            border-top-color: var(--base01);
            color: var(--base1);
        }

        .footer a {
            color: var(--blue);
            text-decoration: none;
        }

        .footer a:hover {
            text-decoration: underline;
        }

        .theme-toggle {
            cursor: pointer;
            padding: 5px 10px;
            background-color: var(--base2);
            border: 1px solid var(--base1);
            border-radius: 4px;
            color: var(--base02);
            font-size: 0.85em;
        }

        html.dark-mode .theme-toggle {
            background-color: var(--base02);
            border-color: var(--base01);
            color: var(--base1);
        }

        .theme-toggle:hover,
        html.dark-mode .theme-toggle:hover {
            background-color: var(--cyan);
            color: var(--base3);
            border-color: var(--cyan);
        }

        .color-picker-wrapper {
            position: relative;
            cursor: pointer;
        }

        .color-picker-wrapper:focus-within .color-preview {
            outline: 2px solid var(--blue);
            outline-offset: 2px;
        }

        #color_picker {
            position: absolute;
            top: 0;
            left: 0;
            opacity: 0;
            width: 100%;
            height: 100%;
            cursor: pointer;
            border: none;
        }
    </style>
</head>
<body>
    <div class="header">
        <h1>LED Controller</h1>
        <div class="links">
            <a href="/health" target="_blank">📊 Health</a>
            <a href="/api/docs" target="_blank">📖 API Docs</a>
        </div>
    </div>
    <div class="status">
        <div class="color-picker-wrapper">
            <div class="color-preview" id="color_preview"></div>
            <input type="color" id="color_picker" title="Click to pick a colour" aria-label="Pick a colour">
        </div>
        <div>
            <strong>LEDs:</strong> __NUM_LEDS__ |
            <span id="rgb_display"></span> |
            <button type="button" id="hex_display" class="hex-button" title="Click to edit"></button>
            <input type="text" id="hex_input" class="hex-input" hidden maxlength="16"
                   aria-label="Hex colour" spellcheck="false" autocomplete="off">
            <div id="sync_status" class="sync-status" role="status" aria-live="polite"></div>
        </div>
    </div>

    <div class="control" id="w_control">
        <label for="w">White (all channels)</label>
        <div class="slider-container">
            <input type="range" min="0" max="255" id="w" class="slider">
            <input type="number" min="0" max="255" id="w_val" class="value-input" aria-label="White value">
        </div>
    </div>
    <div class="control">
        <label for="r">Red</label>
        <div class="slider-container">
            <input type="range" min="0" max="255" id="r" class="slider">
            <input type="number" min="0" max="255" id="r_val" class="value-input" aria-label="Red value">
        </div>
    </div>
    <div class="control">
        <label for="g">Green</label>
        <div class="slider-container">
            <input type="range" min="0" max="255" id="g" class="slider">
            <input type="number" min="0" max="255" id="g_val" class="value-input" aria-label="Green value">
        </div>
    </div>
    <div class="control">
        <label for="b">Blue</label>
        <div class="slider-container">
            <input type="range" min="0" max="255" id="b" class="slider">
            <input type="number" min="0" max="255" id="b_val" class="value-input" aria-label="Blue value">
        </div>
    </div>

    <div class="footer">
        <div>
            <a href="https://github.com/platima/Python-WS2812B" target="_blank">🔗 GitHub Repository</a>
        </div>
        <div>
            <button type="button" class="theme-toggle" id="theme_toggle">Switch to Light Mode</button>
        </div>
    </div>

    <script>
        const INITIAL = __INITIAL_STATE__;
        const CHANNELS = ['r', 'g', 'b'];
        const $ = id => document.getElementById(id);

        // ---- Theme: saved choice wins, otherwise follow the system ----
        const darkQuery = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

        function systemPrefersDark() {
            return !!(darkQuery && darkQuery.matches);
        }

        function savedTheme() {
            const match = document.cookie.match(/(?:^|;\\s*)theme=(dark|light)(?:;|$)/);
            return match ? match[1] : null;
        }

        function setDarkMode(isDark) {
            document.documentElement.classList.toggle('dark-mode', isDark);
            $('theme_toggle').textContent = isDark ? 'Switch to Light Mode' : 'Switch to Dark Mode';
        }

        setDarkMode(document.documentElement.classList.contains('dark-mode'));

        $('theme_toggle').addEventListener('click', () => {
            const isDark = !document.documentElement.classList.contains('dark-mode');
            setDarkMode(isDark);
            // Picking the system's own theme goes back to following the system; anything else is remembered
            if (isDark === systemPrefersDark()) {
                document.cookie = 'theme=; max-age=0; path=/; SameSite=Lax';
            } else {
                document.cookie = 'theme=' + (isDark ? 'dark' : 'light') + '; max-age=31536000; path=/; SameSite=Lax';
            }
        });

        if (darkQuery) {
            const onSystemThemeChange = event => {
                if (!savedTheme()) setDarkMode(event.matches);
            };
            // Safari < 14 only has the older addListener API
            if (darkQuery.addEventListener) {
                darkQuery.addEventListener('change', onSystemThemeChange);
            } else if (darkQuery.addListener) {
                darkQuery.addListener(onSystemThemeChange);
            }
        }

        // ---- Controls ----
        function clamp(value) {
            return Math.max(0, Math.min(255, value));
        }

        function toHex(r, g, b) {
            return '#' + [r, g, b].map(x => x.toString(16).padStart(2, '0')).join('');
        }

        function readRGB() {
            return CHANNELS.map(id => parseInt($(id).value, 10));
        }

        // The one place that makes every control reflect a colour
        function syncControls(r, g, b) {
            const values = { r: r, g: g, b: b };
            CHANNELS.forEach(id => {
                $(id).value = values[id];
                $(id + '_val').value = values[id];
            });
            const white = Math.max(r, g, b);
            $('w').value = white;
            $('w_val').value = white;
            $('w_control').classList.toggle('mixed', !(r === g && g === b));

            const hex = toHex(r, g, b);
            $('color_preview').style.backgroundColor = hex;
            $('rgb_display').textContent = `rgb(${r},${g},${b})`;
            $('hex_display').textContent = hex;
            $('color_picker').value = hex;
        }

        // ---- Sending: at most one request in flight, always finishing on the latest colour ----
        let pending = null;
        let inFlight = false;
        let edits = 0;  // Counts local changes, so a slower /health reply can't overwrite a newer one
        let unsent = false;  // The colour on screen did not reach the LEDs

        function setStatus(message) {
            $('sync_status').textContent = message;
        }

        function sendUpdate(r, g, b) {
            edits++;
            syncControls(r, g, b);
            pending = [r, g, b];
            if (!inFlight) pump();
        }

        async function pump() {
            inFlight = true;
            while (pending) {
                const [r, g, b] = pending;
                pending = null;
                const controller = window.AbortController ? new AbortController() : null;
                const timer = controller ? setTimeout(() => controller.abort(), 5000) : null;
                try {
                    const res = await fetch(`/update?r=${r}&g=${g}&b=${b}`,
                                            controller ? { signal: controller.signal } : {});
                    if (!res.ok) throw new Error('HTTP ' + res.status);
                    unsent = false;
                    setStatus('');
                } catch (err) {
                    unsent = true;
                    setStatus(err.name === 'AbortError'
                        ? '⚠ No response from the controller (the change may still be applied)'
                        : '⚠ LEDs not updated: ' + err.message);
                } finally {
                    if (timer) clearTimeout(timer);
                }
            }
            inFlight = false;
        }

        // Sliders send while dragging
        CHANNELS.forEach(id => {
            $(id).addEventListener('input', () => sendUpdate(...readRGB()));
        });
        $('w').addEventListener('input', () => {
            const w = parseInt($('w').value, 10);
            sendUpdate(w, w, w);
        });

        // Number fields apply on Enter or when leaving the field, so clearing one to retype doesn't switch it off
        function onNumberChange(input, apply) {
            const value = input.valueAsNumber;
            if (isNaN(value)) {
                syncControls(...readRGB());  // Not a number: put the current value back
            } else {
                apply(clamp(Math.round(value)));
            }
        }

        function bindNumber(input, apply, enterAlsoApplies) {
            input.addEventListener('change', () => onNumberChange(input, apply));
            // An unchanged value fires no 'change', so Enter is what retries a colour that failed to send
            input.addEventListener('keydown', event => {
                if (event.key === 'Enter' && (unsent || (enterAlsoApplies && enterAlsoApplies()))) {
                    onNumberChange(input, apply);
                }
            });
        }

        CHANNELS.forEach(id => bindNumber($(id + '_val'), value => {
            $(id).value = value;
            sendUpdate(...readRGB());
        }));
        // While R, G and B differ, Enter on the White level shown applies it to all three
        bindNumber($('w_val'), w => sendUpdate(w, w, w), () =>
            $('w_control').classList.contains('mixed') && $('w_val').value === $('w').value);

        // Commit a half-typed number or hex value before another control handles the press
        document.addEventListener('pointerdown', event => {
            const el = document.activeElement;
            if (el && el !== event.target && el.matches('.value-input, .hex-input')) el.blur();
        }, true);

        // Colour picker
        $('color_picker').addEventListener('input', event => {
            const hex = event.target.value;
            sendUpdate(parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16));
        });

        // ---- Hex editing: Enter applies, Escape cancels, clicking away applies ----
        const hexDisplay = $('hex_display');
        const hexInput = $('hex_input');
        const HEX_WARNING = '⚠ Not a hex colour (expected #rrggbb)';
        let hexCancelled = false;
        let hexRefocus = false;

        hexDisplay.addEventListener('click', () => {
            hexInput.value = hexDisplay.textContent;
            hexDisplay.hidden = true;
            hexInput.hidden = false;
            hexInput.focus();
            hexInput.select();
        });

        hexInput.addEventListener('keydown', event => {
            if (event.key === 'Enter' || event.key === 'Escape') {
                event.preventDefault();
                hexCancelled = event.key === 'Escape';
                hexRefocus = true;
                hexInput.blur();  // The blur handler applies (or discards) the value exactly once
            }
        });

        hexInput.addEventListener('blur', () => {
            const match = hexInput.value.trim().match(/^#?([0-9a-f]{6})$/i);
            if (!hexCancelled && !match) {
                setStatus(HEX_WARNING);
            } else {
                if ($('sync_status').textContent === HEX_WARNING) setStatus('');
                // Re-sending an unchanged value is only useful as a retry after a failed update
                if (!hexCancelled && (unsent || '#' + match[1].toLowerCase() !== hexDisplay.textContent)) {
                    const hex = match[1];
                    sendUpdate(parseInt(hex.slice(0, 2), 16), parseInt(hex.slice(2, 4), 16), parseInt(hex.slice(4, 6), 16));
                }
            }
            hexCancelled = false;
            hexInput.hidden = true;
            hexDisplay.hidden = false;
            if (hexRefocus) hexDisplay.focus();
            hexRefocus = false;
        });

        // ---- Pick up changes made by other clients when this tab comes back into view ----
        let refreshing = false;

        function refreshFromServer() {
            if (refreshing || inFlight || pending) return;
            refreshing = true;
            const seen = edits;
            fetch('/health')
                .then(res => res.ok ? res.json() : null)
                .then(data => {
                    const color = data && data.current_color;
                    // A number field differs from its slider only while it holds an uncommitted edit
                    const typing = !hexInput.hidden || ['w', 'r', 'g', 'b'].some(id => $(id + '_val').value !== $(id).value);
                    // Skip if the user changed something while we were asking, or is mid-edit
                    if (color && seen === edits && !inFlight && !pending && !typing) {
                        syncControls(color.r, color.g, color.b);
                        unsent = false;  // The controls now show what the LEDs show
                        setStatus('');
                    }
                })
                .catch(() => {})
                .then(() => { refreshing = false; });
        }

        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) refreshFromServer();
        });
        window.addEventListener('focus', refreshFromServer);

        syncControls(INITIAL.r, INITIAL.g, INITIAL.b);
    </script>
</body>
</html>
"""

DOCS_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <title>API Documentation - WS2812B LED Controller</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="icon" href="data:,">
    <style>
        body { font-family: monospace; padding: 20px; max-width: 800px; margin: 0 auto; }
        h1, h2 { color: #333; }
        .endpoint { background: #f4f4f4; padding: 15px; margin: 10px 0; border-radius: 5px; }
        .method { color: #0066cc; font-weight: bold; }
        .path { color: #006600; }
        code { background: #e8e8e8; padding: 2px 5px; border-radius: 3px; }
        .example { background: #e8f4f8; padding: 10px; margin: 5px 0; border-left: 3px solid #0066cc; }
    </style>
</head>
<body>
    <h1>🌈 WS2812B LED Controller API</h1>
    <p>Control your RGB LED strip via HTTP GET requests. This controller drives
       <strong>__NUM_LEDS__ LEDs</strong> (index 0-__MAX_INDEX__).</p>

    <div class="endpoint">
        <h2><span class="method">GET</span> <span class="path">/</span></h2>
        <p><strong>Description:</strong> Web-based control interface with colour sliders</p>
        <div class="example">
            <strong>Try it:</strong> <a href="/">Open Control Panel</a>
        </div>
    </div>

    <div class="endpoint">
        <h2><span class="method">GET</span> <span class="path">/update</span></h2>
        <p><strong>Description:</strong> Set every LED to one colour</p>
        <p><strong>Query Parameters:</strong></p>
        <ul>
            <li><code>r</code> - Red value (0-255, optional)</li>
            <li><code>g</code> - Green value (0-255, optional)</li>
            <li><code>b</code> - Blue value (0-255, optional)</li>
        </ul>
        <p>Missing channels keep their value from the last <code>/update</code>. Values outside 0-255 are clamped.</p>
        <p><strong>Response:</strong> Plain text <code>OK</code> on success</p>
        <div class="example">
            <strong>Examples:</strong><br>
            <a rel="nofollow" href="/update?r=255&g=0&b=0">/update?r=255&g=0&b=0</a> - Red<br>
            <a rel="nofollow" href="/update?r=0&g=255&b=0">/update?r=0&g=255&b=0</a> - Green<br>
            <a rel="nofollow" href="/update?r=0&g=0&b=255">/update?r=0&g=0&b=255</a> - Blue<br>
            <a rel="nofollow" href="/update?r=255&g=255&b=255">/update?r=255&g=255&b=255</a> - White<br>
            <a rel="nofollow" href="/update?r=0&g=0&b=0">/update?r=0&g=0&b=0</a> - Off
        </div>
    </div>

    <div class="endpoint">
        <h2><span class="method">GET</span> <span class="path">/update_led</span></h2>
        <p><strong>Description:</strong> Update a single LED colour</p>
        <p><strong>Query Parameters:</strong></p>
        <ul>
            <li><code>index</code> - LED index (0-__MAX_INDEX__, required)</li>
            <li><code>r</code> - Red value (0-255, optional)</li>
            <li><code>g</code> - Green value (0-255, optional)</li>
            <li><code>b</code> - Blue value (0-255, optional)</li>
        </ul>
        <p>Missing channels keep that LED's current value. Values outside 0-255 are clamped.</p>
        <p><strong>Response:</strong> JSON, e.g. <code>{"status": "ok", "index": 0, "r": 255, "g": 0, "b": 0}</code></p>
        <div class="example">
            <strong>Examples:</strong><br>
            <a rel="nofollow" href="/update_led?index=0&r=255&g=0&b=0">/update_led?index=0&r=255&g=0&b=0</a> - First LED red<br>
            <a rel="nofollow" href="/update_led?index=__MID_INDEX__&r=0&g=255&b=0">/update_led?index=__MID_INDEX__&r=0&g=255&b=0</a> - LED __MID_INDEX__ green<br>
            <a rel="nofollow" href="/update_led?index=__MAX_INDEX__&r=0&g=0&b=255">/update_led?index=__MAX_INDEX__&r=0&g=0&b=255</a> - Last LED blue<br>
            <a rel="nofollow" href="/update_led?index=0&r=0&g=0&b=0">/update_led?index=0&r=0&g=0&b=0</a> - Turn off first LED
        </div>
    </div>

    <div class="endpoint">
        <h2><span class="method">GET</span> <span class="path">/health</span></h2>
        <p><strong>Description:</strong> System health check and statistics</p>
        <p><strong>Response:</strong> JSON object with system information</p>
        <div class="example">
            <strong>Try it:</strong> <a href="/health">View Health Status</a>
        </div>
        <p><strong>Response Fields:</strong></p>
        <ul>
            <li><code>status</code> - <code>ok</code>, or <code>degraded</code> if the last SPI write failed</li>
            <li><code>last_error</code> - Error from the failed SPI write (only when degraded)</li>
            <li><code>server_uptime</code> / <code>server_uptime_seconds</code> - Server uptime</li>
            <li><code>updates_processed</code> - Total successful LED updates</li>
            <li><code>num_leds</code> - Number of LEDs</li>
            <li><code>current_color</code> - <code>{"r", "g", "b"}</code> when all LEDs match, otherwise <code>null</code></li>
            <li><code>leds</code> - Each LED's colour as <code>"#rrggbb"</code></li>
            <li><code>system</code> - Platform and resource stats (fields vary by platform)</li>
        </ul>
    </div>

    <div class="endpoint">
        <h2><span class="method">GET</span> <span class="path">/api/docs</span></h2>
        <p><strong>Description:</strong> This documentation page</p>
    </div>

    <div class="endpoint">
        <h2>Errors</h2>
        <p>API errors are JSON: <code>{"error": "message"}</code>. Only GET (and HEAD for the read-only pages) is supported.</p>
        <ul>
            <li><code>400</code> - Missing or non-integer parameter, or index out of range</li>
            <li><code>403</code> - LED change sent by a page on another host (best-effort check; see <code>ALLOW_CROSS_SITE</code> in ws.py)</li>
            <li><code>404</code> - Unknown path</li>
            <li><code>500</code> - The SPI write to the LEDs failed</li>
        </ul>
    </div>

    <hr>
    <p><a href="/">← Back to Control Panel</a></p>
</body>
</html>
"""

# The docs only depend on configuration, so render them once
DOCS_PAGE = (DOCS_TEMPLATE
             .replace("__NUM_LEDS__", str(NUM_LEDS))
             .replace("__MAX_INDEX__", str(NUM_LEDS - 1))
             .replace("__MID_INDEX__", str(min(5, NUM_LEDS - 1)))
             .encode("utf-8"))


# === HTTP Server ===
class BadRequest(Exception):
    """Invalid query parameters; reported to the client as HTTP 400."""


def int_param(query, name, required=False):
    """Read an integer query parameter. Returns None if it is absent and optional."""
    values = query.get(name)
    if not values:
        if required:
            raise BadRequest(f"Missing required parameter '{name}'")
        return None
    try:
        return int(values[0])
    except ValueError:
        raise BadRequest(f"Parameter '{name}' must be an integer") from None


def color_params(query):
    """Read the optional r, g, b parameters, clamped to 0-255 (None where absent)."""
    values = (int_param(query, channel) for channel in "rgb")
    return tuple(None if v is None else max(0, min(255, v)) for v in values)


class LEDRequestHandler(http.server.BaseHTTPRequestHandler):
    """HTTP request handler for LED control interface."""

    timeout = 10                       # Drop connections that go quiet, so they can't tie up a thread forever
    server_version = "WS2812B-Controller"

    def version_string(self):
        """Server header without the exact Python version."""
        return self.server_version

    def log_request(self, code="-", size="-"):
        """Only log errors, not every successful request."""
        if str(getattr(code, "value", code)) != "200":
            super().log_request(code, size)

    def log_message(self, format, *args):
        """Cleaner logging: skip expected timeouts, and cap overlong (client-controlled) fields."""
        if format.startswith("Request timed out"):
            return  # Idle and browser preconnect sockets are normal; the timeout just frees the thread
        args = tuple(a[:200] + "..." if isinstance(a, str) and len(a) > 200 else a for a in args)
        try:
            super().log_message(format, *args)
        except OSError:
            pass  # stderr's reader has gone away; a lost log line mustn't cost the client its response

    def _send(self, code, body, content_type):
        """Send a complete response. The body is built before any headers go out."""
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ALLOW_CROSS_SITE:
            self.send_header("Access-Control-Allow-Origin", "*")  # Let the other host's page read the reply
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_json(self, code, obj, indent=None):
        self._send(code, json.dumps(obj, indent=indent), "application/json")

    def _is_cross_site(self):
        """Did a page on another host send this request? Judged from what the browser tells us."""
        site = self.headers.get("Sec-Fetch-Site")
        if site in ("same-origin", "none"):
            return False
        if site == "cross-site":
            return True
        # Browsers only send Sec-Fetch-Site over HTTPS or to localhost. Without it (a plain http:// LAN
        # address), or for "same-site", compare where the request came from with the host it was sent to.
        source = self.headers.get("Origin") or self.headers.get("Referer")
        if not source:
            # curl, scripts, typed URLs, bookmarks - and, indistinguishably, a page that hides its Referer
            return site is not None
        try:
            # X-Forwarded-Host may be a comma-separated list (chained proxies) or repeated
            hosts = [self.headers.get("Host") or ""]
            for value in self.headers.get_all("X-Forwarded-Host", []):
                hosts += value.split(",")
            own_hosts = {urllib.parse.urlsplit("//" + host.strip()).hostname for host in hosts if host.strip()}
            return urllib.parse.urlsplit(source).hostname not in own_hosts
        except ValueError:
            return True  # Unparseable Origin/Referer/Host

    def _blocked_cross_site(self):
        """
        Refuse LED changes sent by a page on another host (CSRF), e.g. a hidden <img src=".../update?...">.
        This is best-effort, not a guarantee: it only catches requests the browser labels, which in practice
        means pages served over plain http://. Pages on https:// sites send no Referer to an http://
        controller, and any page can ask the browser to leave it out. Keep the controller on a network you
        trust. curl, scripts and the control panel itself are unaffected.
        """
        if ALLOW_CROSS_SITE or not self._is_cross_site():
            return False
        self._send_json(403, {"error": "Cross-site requests are blocked (see ALLOW_CROSS_SITE in ws.py)"})
        return True

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError):
            pass  # Client went away or stalled, mid-request or mid-response; nothing left to tell it

    def do_GET(self):
        """Route GET (and HEAD) requests by exact path."""
        try:
            url = urllib.parse.urlsplit(self.path)
        except ValueError:  # e.g. "GET http://[x/ HTTP/1.1"
            self._send_json(400, {"error": "Bad request"})
            return
        path = url.path.rstrip("/") or "/"
        if self.command == "HEAD" and path in ("/update", "/update_led"):
            # HEAD is only for the read-only pages; it must never change the LEDs
            self.send_response(405)
            self.send_header("Allow", "GET")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        route = self.ROUTES.get(path)
        try:
            if route is None:
                self._send_json(404, {"error": "Not found"})
            else:
                route(self, urllib.parse.parse_qs(url.query))
        except BadRequest as e:
            self._send_json(400, {"error": str(e)})
        except (ConnectionError, TimeoutError):
            raise
        except Exception:
            # A bug in a handler. Every handler builds its whole response before sending, so nothing is half-sent
            traceback.print_exc()
            self._send_json(500, {"error": "Internal server error"})

    do_HEAD = do_GET  # Same routing; _send() leaves the body out

    def _index(self, query):
        """Serve the web control interface."""
        leds, last, _, _ = snapshot()
        # Start the controls on the strip's colour, or the last whole-strip colour if LEDs differ
        initial = leds[0] if all(p == leds[0] for p in leds) else last
        page = (INDEX_TEMPLATE
                .replace("__NUM_LEDS__", str(NUM_LEDS))
                .replace("__INITIAL_STATE__", json.dumps(dict(zip("rgb", initial)))))
        self._send(200, page, "text/html; charset=utf-8")

    def _docs(self, query):
        """API documentation endpoint."""
        self._send(200, DOCS_PAGE, "text/html; charset=utf-8")

    def _health(self, query):
        """Health check endpoint with system stats."""
        leds, _, count, error = snapshot()
        uptime_seconds = time.monotonic() - server_start_time
        uniform = all(p == leds[0] for p in leds)
        health_data = {
            "status": "ok" if error is None else "degraded",
            "server_uptime_seconds": round(uptime_seconds, 2),
            "server_uptime": format_duration(uptime_seconds),
            "updates_processed": count,
            "num_leds": NUM_LEDS,
            "current_color": dict(zip("rgb", leds[0])) if uniform else None,
            "leds": ["#%02x%02x%02x" % p for p in leds],
            "system": get_system_stats(),
        }
        if error is not None:
            health_data["last_error"] = error
        self._send_json(200, health_data, indent=2)

    def _update(self, query):
        """API endpoint for updating all LED colours."""
        if self._blocked_cross_site():
            return
        r, g, b = color_params(query)
        try:
            fill(r, g, b)
        except Exception as e:
            say(f"✗ Error updating LEDs: {e}")
            self._send_json(500, {"error": "Failed to update LEDs"})
            return
        self._send(200, "OK", "text/plain; charset=utf-8")

    def _update_led(self, query):
        """API endpoint for updating an individual LED."""
        if self._blocked_cross_site():
            return
        index = int_param(query, "index", required=True)
        if not 0 <= index < NUM_LEDS:
            raise BadRequest(f"Invalid index: {index}. Must be 0-{NUM_LEDS - 1}")
        r, g, b = color_params(query)
        try:
            r, g, b = set_led(index, r, g, b)
        except Exception as e:
            say(f"✗ Error updating LED {index}: {e}")
            self._send_json(500, {"error": "Failed to update LED"})
            return
        self._send_json(200, {"status": "ok", "index": index, "r": r, "g": g, "b": b})

    ROUTES = {
        "/": _index,
        "/api/docs": _docs,
        "/health": _health,
        "/update": _update,
        "/update_led": _update_led,
    }


class LEDServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """Handles each connection in its own thread, so one slow client can't block the others."""
    allow_reuse_address = True  # Restart immediately instead of waiting out TIME_WAIT
    daemon_threads = True       # Don't wait for open connections when shutting down
    # (Not http.server.ThreadingHTTPServer: its server_bind() does a DNS lookup that can stall on minimal systems.)


def configure_stdout():
    """Line-buffer stdout so logs appear promptly under systemd or redirection, and never crash on emoji."""
    try:
        sys.stdout.reconfigure(line_buffering=True, errors="replace")
    except AttributeError:
        pass  # stdout has been replaced with something that isn't a text stream


def check_config():
    """Catch configuration mistakes up front, with a clear message."""
    problems = []
    if not isinstance(NUM_LEDS, int) or NUM_LEDS < 1:
        problems.append(f"NUM_LEDS must be a whole number of at least 1 (got {NUM_LEDS!r})")
    if not isinstance(DEFAULT_BRIGHTNESS, int) or not 0 <= DEFAULT_BRIGHTNESS <= 255:
        problems.append(f"DEFAULT_BRIGHTNESS must be a whole number from 0 to 255 (got {DEFAULT_BRIGHTNESS!r})")
    if not isinstance(PORT, int) or not 1 <= PORT <= 65535:
        problems.append(f"PORT must be a whole number from 1 to 65535 (got {PORT!r})")
    for problem in problems:
        print(f"✗ {problem}")
    if problems:
        sys.exit(1)


def main():
    configure_stdout()
    check_config()
    init_spi()

    # Bind before touching the LEDs, so a second instance fails cleanly instead of overwriting the strip
    try:
        httpd = LEDServer((BIND_ADDRESS, PORT), LEDRequestHandler)
    except OSError as e:
        print(f"✗ Cannot listen on port {PORT}: {e}")
        if e.errno == errno.EADDRINUSE:
            print("  Is another instance already running?")
        elif e.errno == errno.EACCES:
            print("  Ports below 1024 need root.")
        elif e.errno == errno.EADDRNOTAVAIL or isinstance(e, socket.gaierror):
            print(f"  BIND_ADDRESS {BIND_ADDRESS!r} isn't an IPv4 address of this device (yet?).")
        close_spi(clear=False)  # The strip may belong to the instance that is already running
        sys.exit(1)

    def request_stop(signum, frame):
        # Ask serve_forever() to return rather than raising here, so a repeated signal can't interrupt cleanup
        global stop_requested
        stop_requested = True
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    # `kill` / `systemctl stop`, and closing the terminal or SSH session, shut down as cleanly as Ctrl+C
    signal.signal(signal.SIGTERM, request_stop)
    if hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) == signal.SIG_DFL:  # Leave nohup's choice alone
        signal.signal(signal.SIGHUP, request_stop)

    exit_code = 0
    try:
        # Run ring animation once at startup to indicate readiness
        print("  Running startup animation...")
        run_ring_animation(NUM_LEDS, DEFAULT_BRIGHTNESS, delay=RING_SPEED)
        if stop_requested:
            return  # Asked to stop before startup finished; the finally block below still cleans up

        # Initialise LEDs to the default colour
        fill()
        print(f"✓ Initialised {NUM_LEDS} LEDs")

        host = BIND_ADDRESS if BIND_ADDRESS not in ("", "0.0.0.0") else get_local_ip()
        print(f"\n{'=' * 50}")
        print("🌈 WS2812B LED Controller Started")
        print(f"{'=' * 50}")
        print(f"  Control Panel: http://{host}:{PORT}")
        print(f"  API Docs:      http://{host}:{PORT}/api/docs")
        print(f"  Health Check:  http://{host}:{PORT}/health")
        print(f"  LEDs:          {NUM_LEDS} connected")
        print(f"{'=' * 50}")
        print("\nPress Ctrl+C to stop the server\n")

        httpd.serve_forever()  # Returns when a stop signal arrives
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(f"\n✗ Fatal error: {e}")
        exit_code = 1
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # A second Ctrl+C mustn't abort the cleanup
        try:
            if exit_code == 0:
                say("\n\n⏹ Shutting down gracefully...")
            httpd.server_close()
        finally:
            close_spi()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
