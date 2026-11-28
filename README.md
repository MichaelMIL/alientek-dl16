# ATK DL16 Plus — open driver & web app

A reverse-engineered, pure-Python driver for the **ALIENTEK ATK DL16 Plus** 16-channel USB
logic analyzer, plus a browser-based analyzer app built on it.

![ATK Logic web app](docs/images/webapp_overview.png)

<p align="center">
  <img src="docs/images/device_top.png" alt="ATK DL16" height="170">
  &nbsp;&nbsp;
  <img src="docs/images/device_header.png" alt="20-pin header" height="90">
</p>

## What works

* **Capture** all 16 channels at **20 MS/s**, 10 M samples (500 ms) per capture, with no
  frame loss — straight from Python over libusb.
* **Continuous capture** — back-to-back captures every ~0.65 s (~72–77 % time coverage).
* **Decoders** — UART, SPI, I²C.
* **Web app** — waveform viewer with zoom/pan/cursors/measurements, live serial console,
  capture history, software trigger, recording to disk, search, light/dark themes.
* **Export** — sigrok `.sr` (PulseView), `.vcd` (with real timing across captures), `.csv`.
* **Headless recorder** — `atk_record.py` for long unattended sessions.
* **MCP server** — `atk_mcp.py` lets AI assistants capture, measure and decode
  ("what is CH2 printing?") — captures show up live in the web app. All 18 tools tested
  live on the hardware ([results](docs/mcp-server.md#live-test-on-hardware)).
* **Protocol documentation** — every command, response and stream field written down.

| Decoded UART in the web app | The same capture in PulseView |
|:---:|:---:|
| ![UART zoom](docs/images/webapp_uart_zoom.png) | ![PulseView](docs/images/pulseview_sr.png) |

## Quick start

```bash
# 1. environment
python3 -m venv myenv && source myenv/bin/activate
pip install -r requirements.txt

# 2. let normal users open the analyzer (once)
echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="ffcc", MODE="0666"' \
  | sudo tee /etc/udev/rules.d/99-atk-logic-analyzer.rules
sudo udevadm control --reload-rules && sudo udevadm trigger

# 3a. web app
python3 atk_server.py --open                 # → http://127.0.0.1:8080

# 3b. or let an AI assistant drive it (Claude Code picks up .mcp.json in this repo)
claude mcp add atk-logic -- "$PWD/myenv/bin/python3" "$PWD/atk_mcp.py"

# 3c. or record from the command line
python3 atk_record.py --uart 2:115200        # prints decoded UART on CH02, saves to recordings/
```

```python
# 3d. or use the library
from atk_driver import ATK
import atk_analysis as A

with ATK() as dev:
    dev.init()
    cap = dev.capture()
sigs = A.signals_from_packed(cap.packed)
print("".join(a["text"] for a in A.decode_uart(sigs[1], cap.rate, 115200)))
```

**Requirement:** the vendor software (`ATK-Logic`, installed in `/opt/apps/atk-logic/`)
must be present. After each power-up the device needs a vendor initialisation; the driver
starts ATK-Logic for a few seconds, then kills it, automatically. All capturing is done by
this project's code.

## Documentation

| | |
|---|---|
| [docs/reverse-engineering.md](docs/reverse-engineering.md) | How the protocol was reverse-engineered, step by step |
| [docs/protocol.md](docs/protocol.md) | Protocol reference |
| [docs/python-library.md](docs/python-library.md) | Driver / analysis API, recorder CLI, file formats |
| [docs/web-app.md](docs/web-app.md) | Web app guide and API |
| [docs/mcp-server.md](docs/mcp-server.md) | MCP server for AI assistants |
| [docs/hardware.md](docs/hardware.md) | The analyzer and the D1 mini test rig |
| [Presentation (PDF)](docs/presentation/alientek-dl16-presentation.pdf) | 22 slides: the project, how we took control of the device, and the MCP server |

## How it works, in one picture

![Boot and capture sequence](docs/images/capture_sequence.svg)

* Commands are 510-byte packets or 2048-byte packets made of four 512-byte records whose
  16-bit words interleave into `0a type len payload checksum`.
* After the trigger command the device streams 2048-byte frames: one frame per channel in
  rotation, 1-bit samples, LSB first, closed by an `00 0b` trailer.
* The host must keep ~32 bulk transfers queued, or the device aborts the capture.

Details: [docs/protocol.md](docs/protocol.md).

## Limitations

* **Sample rate and depth are fixed** (20 MS/s, 10 M samples). Commands end in a 4-byte
  checksum that isn't a standard CRC; until it's solved only commands captured from the
  vendor app can be sent. Hardware triggers, buffer mode (up to 500 MS/s), thresholds and
  the PWM outputs are therefore not available yet.
* Continuous capture has ~150–200 ms gaps between 500 ms captures.
* The vendor app is still needed once per power-up.

## Project layout

```
atk_driver.py        driver: init / boot / capture (libusb1, async)
atk_analysis.py      edge lists, decoders, exporters
atk_server.py        web app backend (aiohttp)
web/                 web app front end (HTML/CSS/JS, no build step)
atk_record.py        headless continuous recorder
atk_mcp.py           MCP server (AI-assistant control, via the web backend)
.mcp.json            registers atk_mcp.py with Claude Code in this repo
boot.py              protocol constants + standalone boot test
esp_hello/main.py    MicroPython test signal for a Wemos D1 mini
docs/                documentation, images, image-generation tools
recordings/          saved sessions (from Rec / atk_record.py)
usb_captures/        Wireshark traces of the vendor app (filtered to the analyzer's traffic)
stream.py, decode.py, capture.py, usb_connect.py, …   earlier experiments
boot_sequence.md, boot_no_wait.md                      early notes (superseded by docs/)
```

## License

[MIT](LICENSE) — covers the code, documentation and the diagrams/screenshots made for this
project. **Not** covered: the three product photos `docs/images/device_*.png`, which are
from the ATK-Logic user manual and remain © ALIENTEK.

## Disclaimer

Independent interoperability project, not affiliated with or endorsed by ALIENTEK.
