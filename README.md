<img align="right" src="https://visitor-badge.laobi.icu/badge?page_id=platima.Python-WS2812B" height="20" />

# WS2812B LED Controller

A Python-based HTTP server for controlling WS2812B (NeoPixel) RGB LED strips or [Ring LEDs](https://shop.plati.ma/products/ws2812-rgb-led-ring) via SPI interface on nearly any [Single Board Computer (SBC) / eSBC / DevBoard / EvalBoard / ESB](https://github.com/platima/Board-Taxonomies) running Linux, including Busybox/Buildroot!

Tested on [Luckfox Pico Ultra W](https://shop.plati.ma/products/luckfox-pico-ultra) with the Buildroot image and a [MIS5001 Camera](https://shop.plati.ma/products/luckfox-mis5001-5mp-wide-angle-lens-camera-module)

## Features

- 🌐 **Web Interface** - Modern, responsive control panel with Solarized theme
- 🎨 **Colour Picker** - Click the colour preview for a visual colour picker
- 🌓 **Dark Mode** - Follows your system theme, with a manual toggle remembered in a cookie
- 🔌 **REST API** - Control LEDs programmatically via HTTP requests
- 💡 **Individual LED Control** - Update single LEDs via API
- 📊 **Health Monitoring** - Real-time system stats and status endpoint
- 🧵 **Threaded Server** - A slow or idle client can't block anyone else, and every LED update happens under a single lock
- 🛡️ **Error Handling** - Clear startup errors, JSON error responses, and a `degraded` health status if an SPI write fails
- 🔒 **Safer Defaults** - No file serving, best-effort blocking of LED changes sent by other websites' pages, and an option to listen on one interface only (see [Security](#security))
- 🎨 **Startup Animation** - Ring animation on startup to verify LEDs
- 📖 **API Documentation** - Built-in documentation page with clickable examples
- 🎯 **Hex Editing** - Click hex values to edit colours directly

## Hardware Requirements

- SBC (any model with SPI support)
- WS2812B LED strip (NeoPixels)
- Appropriate power supply for your LED strip
- A 3.3V to 5V level shifter for the data line (recommended, see [Wiring](#wiring-diagram))

## Software Requirements

- Python 3.10+ (uses native standard library only!)
- SPI enabled on your SBC
- `spidev` Python package (Linux only, see requirements.txt)
- Works on minimal Linux distributions like Buildroot

## Installation

### 1A. Enable SPI on Raspberry Pi

```bash
sudo raspi-config
# Navigate to: Interface Options -> SPI -> Enable
```

**Pin the core clock (Pi 3, Pi 4, Zero W, Zero 2 W).** On these boards the SPI clock is divided down from the VPU core clock, which speeds up and slows down with load. The SPI driver only reads the core clock once at boot, so whenever it changes the LED timing is thrown off, and the strip shows wrong colours, all white or nothing at all. Add this to `/boot/firmware/config.txt` (`/boot/config.txt` on older releases) and reboot:

```ini
core_freq_fixed=1
```

Alternatively, use `core_freq=250` on a Pi 3 / Zero W / Zero 2 W, or `core_freq_min=500` on a Pi 4 / 400 / CM4. The Pi 5 isn't affected, as its SPI runs off the RP1 chip.

### 1B. Enable SPI on Luckfox SBC

```bash
sudo luckfox-config
# Navigate to: Advanced -> SPI -> [Choose your port] -> enable
```
Note: You may need to disable RGB and PWM5

Example Luckfox Pico Ultra W `/etc/luckfox.cfg`
```
SPI0_M0_CS_ENABLE=0
SPI0_M0_MODE=1
RGB_ENABLE=0
TS_ENABLE=0
CSI_ENABLE=1
PWM5_M2_STATUS=0
SPI0_M0_STATUS=1
SPI0_M0_MISO_ENABLE=0
SPI0_M0_SPEED=2400000
USB_MODE=peripheral
```

### 2. Clone Repository

```bash
git clone https://github.com/platima/Python-WS2812B
cd Python-WS2812B
```

### 3. Install Dependencies

**Raspberry Pi OS** - `spidev` is packaged, and usually already installed:

```bash
sudo apt install python3-spidev
```

Recent Raspberry Pi OS releases block system-wide `pip install` (`externally-managed-environment`, see PEP 668). If you'd rather use pip, do it in a virtual environment:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python ws.py    # run the server with the venv's Python
```

**Buildroot** - enable `BR2_PACKAGE_PYTHON_SPIDEV` (`python-spidev` under *External python modules* in `make menuconfig`) and rebuild your image. `python3 -c "import spidev"` tells you if it's already there.

## Configuration

Edit the constants at the top of `ws.py`:

```python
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
```

- **NUM_LEDS** - Each frame (3 + 9 × NUM_LEDS + 90 bytes) has to go out as one SPI transfer, because splitting it can latch half a frame. The kernel's default 4096-byte spidev buffer therefore allows up to **444 LEDs**, and ws.py checks this at startup. For longer strips, add `spidev.bufsiz=65536` to the kernel command line (on Raspberry Pi OS, append it to the single line in `/boot/firmware/cmdline.txt`) and reboot. ws.py reads the current limit from `/sys/module/spidev/parameters/bufsiz`. The hard ceiling is 65535 bytes per transfer (7271 LEDs), which is the most py-spidev sends in one go.
- **SPI_BUS / SPI_DEVICE** - Match the `/dev/spidev*` device your SPI port shows up as.
- **SPI_SPEED_HZ** - Leave it at 2.4 MHz (see [Technical Details](#technical-details)).
- **BIND_ADDRESS / ALLOW_CROSS_SITE** - See [Security](#security).

## Usage

### Start the Server

```bash
python3 ws.py
```

You should see:

```
✓ SPI initialised successfully
  Running startup animation...
✓ Initialised 16 LEDs

==================================================
🌈 WS2812B LED Controller Started
==================================================
  Control Panel: http://192.168.1.50:8080
  API Docs:      http://192.168.1.50:8080/api/docs
  Health Check:  http://192.168.1.50:8080/health
  LEDs:          16 connected
==================================================

Press Ctrl+C to stop the server
```

### Run at Boot (optional)

ws.py shuts down cleanly on SIGTERM and line-buffers its output, so it works well as a systemd service. Create `/etc/systemd/system/ws2812b.service`, adjusting the user and path (and using `.venv/bin/python` if you installed `spidev` in a venv):

```ini
[Unit]
Description=WS2812B LED Controller
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 /home/pi/Python-WS2812B/ws.py
User=pi
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now ws2812b
journalctl -u ws2812b -f    # follow the log
```

The user needs access to `/dev/spidev*` (see [Permission Denied](#permission-denied)).

Images that use BusyBox init (the Buildroot default, including the Luckfox image) have no systemd. Start it from an `/etc/init.d/S99ws2812b` script instead, in the background so the boot can finish:

```sh
start-stop-daemon -S -b -m -p /var/run/ws2812b.pid -x /usr/bin/python3 -- /root/ws.py
```

`start-stop-daemon -K -p /var/run/ws2812b.pid` stops it again (that sends SIGTERM, which ws.py handles cleanly).

## API Endpoints

The examples below use `192.168.1.50`; use the address from your startup banner.

### 🎨 Control Panel
**GET** `/`

Interactive web interface with:
- RGB sliders with synchronised number inputs (typed values apply on Enter or when you leave the field)
- White slider that sets all three channels (it follows the brightest channel, and dims while they differ)
- Visual colour picker (click the colour preview box)
- Dark/light mode that follows your system; the toggle remembers your choice in a cookie, and toggling back to the system's theme follows the system again
- Real-time colour preview showing `rgb()` and hex values
- Clickable hex value for direct editing (Enter applies, Escape cancels)
- Smooth dragging: at most one request in flight, always finishing on the latest colour, with a warning if an update fails
- Re-syncs when you switch back to the tab, so changes made by other clients show up

### 🔄 Update All LEDs
**GET** `/update`

Set every LED to one colour via query parameters.

**Query Parameters:**
- `r` - Red value (0-255, optional)
- `g` - Green value (0-255, optional)
- `b` - Blue value (0-255, optional)

Missing channels keep their value from the last whole-strip colour (the last `/update`, or the startup white), so `/update?g=255` keeps that red and blue. With no parameters it re-applies that colour to every LED. Values outside 0-255 are clamped. Returns plain text `OK`.

**Examples:**
```bash
# Set all LEDs to red
curl "http://192.168.1.50:8080/update?r=255&g=0&b=0"

# Set all LEDs to purple
curl "http://192.168.1.50:8080/update?r=128&g=0&b=128"

# Turn off all LEDs
curl "http://192.168.1.50:8080/update?r=0&g=0&b=0"
```

### 💡 Update Individual LED
**GET** `/update_led`

Update a single LED colour via query parameters.

**Query Parameters:**
- `index` - LED index (0 to NUM_LEDS-1, required)
- `r` - Red value (0-255, optional)
- `g` - Green value (0-255, optional)
- `b` - Blue value (0-255, optional)

Missing channels keep that LED's current value, and values outside 0-255 are clamped. Returns the colour the LED is now set to:

```json
{"status": "ok", "index": 0, "r": 255, "g": 0, "b": 0}
```

The next `/update` sets every LED again, including ones changed here.

**Examples:**
```bash
# Set first LED to red
curl "http://192.168.1.50:8080/update_led?index=0&r=255&g=0&b=0"

# Set LED 5 to green
curl "http://192.168.1.50:8080/update_led?index=5&r=0&g=255&b=0"

# Turn LED 3's blue all the way up, leaving its red and green alone
curl "http://192.168.1.50:8080/update_led?index=3&b=255"

# Turn off last LED (index 15 for 16 LEDs)
curl "http://192.168.1.50:8080/update_led?index=15&r=0&g=0&b=0"
```

### 📊 Health Check
**GET** `/health`

Returns system status and statistics in JSON format.

**Example Response** (arrays condensed):
```json
{
  "status": "ok",
  "server_uptime_seconds": 3600.52,
  "server_uptime": "1h 0m 0s",
  "updates_processed": 142,
  "num_leds": 16,
  "current_color": {
    "r": 128,
    "g": 64,
    "b": 255
  },
  "leds": [
    "#8040ff", "#8040ff", "#8040ff", "#8040ff", "#8040ff", "#8040ff", "#8040ff", "#8040ff",
    "#8040ff", "#8040ff", "#8040ff", "#8040ff", "#8040ff", "#8040ff", "#8040ff", "#8040ff"
  ],
  "system": {
    "platform": "Linux",
    "platform_release": "5.10.17-v7l+",
    "python_version": "3.10.2",
    "cpu_count": 4,
    "memory": {
      "total_mb": 3906.3,
      "available_mb": 2453.1,
      "used_percent": 37.2
    },
    "load_average": [0.45, 0.52, 0.48],
    "cpu_temp_c": 42.8,
    "system_uptime": "5h 23m"
  }
}
```

| Field | Meaning |
|---|---|
| `status` | `"ok"`, or `"degraded"` if the last SPI write failed (the next successful write clears it) |
| `last_error` | Only present when degraded: the error from the failed SPI write |
| `server_uptime`, `server_uptime_seconds` | Time since the server started (unaffected by clock changes) |
| `updates_processed` | Successful LED updates, including the startup colour |
| `num_leds` | `NUM_LEDS` from ws.py |
| `current_color` | `{"r", "g", "b"}` when every LED shows the same colour, otherwise `null` |
| `leds` | Every LED's colour as `"#rrggbb"`, starting at index 0 |
| `system` | Platform and resource stats |

`leds` and `current_color` always reflect the last frame that was successfully sent to the strip.

**Note:** System stats use native Python and the `/proc` and `/sys` filesystems (Linux only). `memory`, `load_average`, `cpu_temp_c` and `system_uptime` only appear where available.

### 📖 API Documentation
**GET** `/api/docs`

Built-in API documentation with clickable examples, matched to your `NUM_LEDS`.

### ⚠️ Errors

API errors come back as JSON, e.g. `{"error": "Invalid index: 99. Must be 0-15"}`:

| Status | When |
|---|---|
| `400` | `index` is missing or out of range, or a parameter isn't an integer |
| `403` | A browser sent `/update` or `/update_led` on behalf of a page on another host, and `ALLOW_CROSS_SITE` is off (see [Security](#security)) |
| `404` | Unknown path |
| `500` | The SPI write to the LEDs failed (`/health` then reports `degraded`) |

Only GET is supported (plus HEAD for `/`, `/health` and `/api/docs`). Other methods get Python's standard `501` HTML page, and `HEAD` on `/update` or `/update_led` returns `405` with an empty body.

## Example Clients

The [`examples/`](examples) folder has three small clients you can run from any machine that can reach the controller:

| Script | Needs | What it does |
|---|---|---|
| `example_client.py` | Python 3 (standard library only) | Checks `/health`, then offers a menu: rainbow cycle, breathing effects, solid colours, off |
| `example_client.sh` | Any POSIX shell (sh, dash, bash, BusyBox ash) and curl | Sets a preset colour by name or `r g b` values (`-` keeps a channel), or shows `health` |
| `example_client.ps1` | Windows PowerShell 5.1 or PowerShell 7 | Presets, `-R`/`-G`/`-B` (leave one out to keep it), `-Off`, `-Health`, `-Rainbow` and `-Breathe` |

They default to `http://localhost:8080`. Point them at your controller with the `LED_CONTROLLER_URL` environment variable (all three), or with `--url` (Python) / `-Url` (PowerShell):

```bash
export LED_CONTROLLER_URL=http://192.168.1.50:8080
sh examples/example_client.sh red
sh examples/example_client.sh 255 - -    # change red only
python3 examples/example_client.py --url http://192.168.1.50:8080
```

```powershell
powershell -ExecutionPolicy Bypass -File .\examples\example_client.ps1 -Color red -Url http://192.168.1.50:8080
```

Windows PowerShell blocks scripts by default, hence `-ExecutionPolicy Bypass`. In PowerShell 7 (`pwsh`), or once you've run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, plain `.\examples\example_client.ps1 -Color red` works too.

All three exit with a non-zero code if the controller can't be reached or reports an error, so they're handy in scripts.

## Security

There's no authentication: anyone who can reach the port can change the LEDs and read `/health`, which includes your platform, kernel and Python versions. That's fine on a home network you trust, but:

- **Don't port-forward it** or otherwise expose it to the internet.
- **Cross-site requests are blocked on a best-effort basis.** A web page on another host can make your browser send requests to the controller, e.g. with a hidden `<img src="http://192.168.1.50:8080/update?r=255">` or a redirect. ws.py answers `403` when the browser says the request came from another host: `Sec-Fetch-Site` where the browser sends it (only over HTTPS or to localhost), otherwise the `Origin` / `Referer` host compared with the host the request was sent to. In practice that catches pages served over plain `http://`. Pages served over `https://` send none of these headers to an `http://` controller, so their requests look like curl and are accepted (some browsers separately block or ask before a public website can reach LAN addresses), and any page can opt out with a `no-referrer` policy. Treat this as a guard against accidents, not a defence: the trusted network is the real protection. curl, scripts, the example clients and the control panel itself aren't affected, and a page on the same host (any port) counts as same-site.
- **Your own dashboard on another host?** If its page calls `/update` from the browser, set `ALLOW_CROSS_SITE = True`. That turns the check off and adds `Access-Control-Allow-Origin: *`, so the page's `fetch()` can read the replies (including `/health`). Behind a reverse proxy, pass the original `Host` header through (or set `X-Forwarded-Host`), otherwise the control panel's own requests look cross-site.
- **Limit the interfaces** it listens on with `BIND_ADDRESS`, e.g. just your LAN address instead of every interface (on a Luckfox that includes the USB gadget network). `"127.0.0.1"` keeps it local to the device.
- **DNS rebinding** also gets around the cross-site check, because there's no `Host` allowlist: a malicious website that rebinds its hostname to your controller's IP can still read `/health` (and change the LEDs). Many routers have DNS rebind protection that blocks this.

## Wiring Diagram

```
SBC                   WS2812B LED Strip
------------          -----------------
MOSI GPIO ----------> Data In (DIN)
GND ----------------> GND
                      +5V (from separate power supply)
```

On a Raspberry Pi, SPI0 MOSI is GPIO 10 (physical pin 19).

**Important:** 
- Use a separate 5V power supply for the LEDs (don't power from the SBC), and connect its GND to the SBC's GND
- Use a level shifter for the data line (3.3V → 5V), e.g. a 74AHCT125. The original WS2812B datasheet needs a logic high of at least 0.7 × VDD (3.5V on a 5V supply), which 3.3V logic doesn't meet. Many newer (V5) parts accept 3.3V and work without one, but it depends on the part
- Add a 300-470Ω resistor in series with the data line
- Add a 1000μF capacitor across the LED strip power supply

## Technical Details

### SPI Configuration
- **Device:** `/dev/spidev0.0` (`SPI_BUS`, `SPI_DEVICE`)
- **Speed:** 2.4 MHz (`SPI_SPEED_HZ`), so one SPI bit lasts 417 ns
- **Mode:** MSB-first, 8-bit words (set explicitly at startup)
- **Encoding:** Each bit is represented as 3 SPI bits, sent in GRB order using a precomputed lookup table
  - `0` bit → `0b100` (417 ns high, 833 ns low)
  - `1` bit → `0b110` (833 ns high, 417 ns low)
- **Frame:** 3 zero bytes, 9 bytes per LED, then 90 zero bytes (≥ 300 µs low), sent as a single transfer with `xfer2` (`xfer3` for frames over 4096 bytes). Both send the SPI speed with every transfer, so another program opening the same device can't change the timing. The trailing low period latches the frame (the WS2812B-V5 needs ≥ 280 µs) and keeps even a 1-LED frame above the Raspberry Pi's 96-byte DMA threshold; shorter transfers get an idle clock after every byte, which corrupts this encoding.
- **Timing:** Within the original WS2812B datasheet (±150 ns). It's outside the newer WS2812B-V5's spec on two counts: T0H is 417 ns (V5: 220-380 ns) and T1L is 417 ns (V5: ≥ 580 ns). Most parts tolerate this, but it hasn't been verified on V5 hardware. The encoding only works between about 2.2 and 2.8 MHz, so changing the SPI speed won't fix colour problems.

### Concurrency
- Threaded HTTP server: each connection gets its own thread, and connections that go quiet are dropped after 10 s, so an idle socket (a browser preconnect, a port scanner) can't block anyone else
- Each `/update` or `/update_led` works out its colours, writes the frame and records the new state under a single lock acquisition, so concurrent requests can't interleave
- The new state is only committed after the SPI write succeeds, so `/health` never reports colours that weren't sent
- The web UI keeps at most one request in flight and always finishes on the latest colour

### Error Handling
- Clear messages and exit code 1 if `spidev` is missing, the SPI device can't be opened, the port is in use, or the strip is too long for the SPI buffer
- The port is bound before the startup animation, so a second copy fails fast instead of animating over the running strip
- A failed SPI write returns `500` and sets `/health` to `degraded` with the error
- Ctrl+C, SIGTERM (`systemctl stop`) and SIGHUP (closing the terminal or SSH session) shut down cleanly, even during the startup animation: the server closes, the LEDs are optionally turned off (`CLEAR_ON_EXIT`) and SPI is released
- Log output is line-buffered, so it shows up straight away in `journalctl` or a log file

## Troubleshooting

### spidev Module Missing
```
✗ The 'spidev' Python module is not installed.
  Raspberry Pi OS: sudo apt install python3-spidev
  Other systems:   pip install spidev  (Buildroot: enable BR2_PACKAGE_PYTHON_SPIDEV)
```
**Solution:** See [Install Dependencies](#3-install-dependencies).

### SPI Initialisation Failed
```
✗ Failed to initialise SPI on /dev/spidev0.0: [Errno 2] No such file or directory
  Make sure SPI is enabled and you have the necessary permissions.
```
**Solution:** Enable SPI via `sudo raspi-config` (Raspberry Pi) or `sudo luckfox-config` (Luckfox) and reboot. Then check `ls /dev/spidev*` and set `SPI_BUS` / `SPI_DEVICE` to match.

### Permission Denied
```
✗ Failed to initialise SPI on /dev/spidev0.0: [Errno 13] Permission denied
  Make sure SPI is enabled and you have the necessary permissions.
```
**Solution:** On Raspberry Pi OS, add your user to the SPI group:
```bash
sudo usermod -a -G spi $USER
# Log out and back in
```
On BusyBox/Buildroot images you're usually root already, so just run it as root. Otherwise `chmod 666 /dev/spidev0.0` works until the next reboot; to make it stick, add a udev rule (or an `/etc/mdev.conf` line on BusyBox mdev) that gives your user's group access.

### Port Already in Use
```
✓ SPI initialised successfully
✗ Cannot listen on port 8080: [Errno 98] Address already in use
  Is another instance already running?
✓ SPI connection closed
```
**Solution:** Another copy of ws.py (or another program) is using the port. Stop it, e.g. `sudo systemctl stop ws2812b` or `pkill -f ws.py`, or change `PORT`. `[Errno 13] Permission denied` here means a port below 1024 without root.

### Too Many LEDs for the SPI Buffer
```
✗ NUM_LEDS = 445 needs 4098-byte SPI frames, but the limit is 4096 bytes (max 444 LEDs).
  Raise the kernel limit, e.g. add spidev.bufsiz=65536 to the kernel command line.
```
**Solution:** See `NUM_LEDS` under [Configuration](#configuration).

### LEDs Show Wrong Colours
- Check wiring (MOSI to DIN)
- Verify power supply voltage (should be 5V)
- On a Raspberry Pi 3, 4, Zero W or Zero 2 W, pin the core clock (see [1A](#1a-enable-spi-on-raspberry-pi)), especially if the colours change with CPU load. Don't change the SPI speed; this encoding needs about 2.2-2.8 MHz
- Add a level shifter if the first LED flickers or shows the wrong colour
- Check if your LEDs are WS2812B (not WS2811 or SK6812). This controller sends 24-bit GRB only, so RGBW strips won't work, and the White slider just sets R, G and B together

### LEDs Not Responding
- Check power supply
- Verify SPI is enabled
- Check first LED isn't damaged
- Ensure proper ground connection
- Check `/health`: `"degraded"` with a `last_error` means SPI writes are failing

## Development

### Running Tests
No automated tests yet (TODO!). In the meantime, ws.py runs fine without hardware if you put a stub `spidev.py` next to it:

```python
class SpiDev:
    def open(self, bus, device): pass
    def close(self): pass
    def xfer2(self, data): return data
    xfer3 = xfer2
```

### Code Quality
The code includes:
- Comprehensive docstrings
- Standard library only (plus `spidev`)
- Error handling with clear messages
- A single lock around all shared LED state
- Resource cleanup on exit

## Licence

See LICENSE file for details.

## Contributing

Pull requests are welcome! Please ensure:
- Code follows existing style
- Docstrings are included
- Error handling is appropriate
- Shared LED state is only changed while holding `lock`

## Changelog

### v2.2.0 (Current)
- ✅ Fixed one idle connection (e.g. a browser preconnect) freezing the whole controller: threaded server with a 10 s timeout
- ✅ Fixed a busy port hiding behind a "Started" banner: the port is bound before the LEDs are touched, failures exit with code 1, and quick restarts work
- ✅ LED updates are atomic: one lock acquisition, with state committed only after a successful SPI write
- 🔒 Handler no longer inherits file serving (`HEAD` could reveal files in the working directory); unknown paths return 404
- 🔒 Best-effort blocking of LED changes sent by other (plain-HTTP) websites' pages (`ALLOW_CROSS_SITE`), new `BIND_ADDRESS` option, and no Python version in the `Server` header
- ✨ `/health` adds `leds` and reports `degraded` + `last_error` after a failed SPI write; `current_color` is `null` when LEDs differ; uptime ignores clock changes
- ✨ `/update_led` keeps unspecified channels and requires `index`; errors are consistent JSON
- 🔧 Frames end with a ≥ 300 µs latch (also fixes short strips on the Raspberry Pi), faster lookup-table encoding, and a startup check that the frame fits the SPI buffer
- 🔧 New `SPI_BUS`, `SPI_DEVICE`, `SPI_SPEED_HZ` and `CLEAR_ON_EXIT` options; SIGTERM and SIGHUP shut down cleanly and logs are line-buffered for systemd
- 🎨 Web UI: smoother slider updates with error reporting, Escape cancels hex edits, number fields no longer act on every keystroke, picker and White slider stay in sync, re-syncs on tab focus, no dark-mode flash, older Safari fix, accessibility labels and better light-theme contrast
- 🔧 Example clients: `LED_CONTROLLER_URL` for all three, request timeouts, non-zero exit codes on failure, the server's error message shown, PowerShell client works in Windows PowerShell 5.1, shell client runs in any POSIX shell
- 📖 README: Raspberry Pi core clock, apt install, security notes, example clients and more troubleshooting

### v2.1.0
- ✨ Added visual colour picker (click colour preview box)
- ✨ Solarized dark/light theme with system preference detection
- ✨ Manual theme toggle with cookie persistence
- ✨ RGB and hex value display in status bar
- ✨ Clickable hex editing for direct colour input
- ✨ Synchronised sliders and number inputs
- ✨ Individual LED control API endpoint (`/update_led`)
- ✨ Footer with GitHub link and theme toggle
- 🔧 Improved startup messages with IP address detection

### v2.0.0
- ✅ Fixed race condition in LED state updates
- ✅ Added comprehensive error handling
- ✅ Improved resource management with atexit
- ✅ Added health check endpoint with system stats
- ✅ Added API documentation endpoint
- ✅ Enhanced logging and status messages
- ✅ Native Python system monitoring (no external deps needed!)
- ✅ Improved thread safety
- ✅ Buildroot compatible (minimal dependencies)

### v1.0.0
- Initial release
- Basic web interface
- SPI control of WS2812B LEDs
- Startup animation
