# ATK DL16 Plus — open driver, web app & protocol tools

[![release](https://img.shields.io/github/v/release/MichaelMIL/alientek-dl16)](https://github.com/MichaelMIL/alientek-dl16/releases/latest)
[![tests](https://github.com/MichaelMIL/alientek-dl16/actions/workflows/tests.yml/badge.svg)](https://github.com/MichaelMIL/alientek-dl16/actions/workflows/tests.yml)
[![license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Open tools for the **ALIENTEK ATK DL16 Plus** 16-channel USB logic analyzer, built on a
reverse-engineered, pure-Python driver — **no vendor software needed**:

- a **browser-based analyzer** (capture, view, measure, decode, record, export),
- **protocol auto-detection** and a **protocol library** of 200+ decoders,
- an **MCP server** that lets AI assistants drive the analyzer — and write new decoders,
- a fully documented USB protocol.

![ATK Logic web app](docs/images/webapp_overview.png)

<p align="center">
  <img src="docs/images/device_top.png" alt="ATK DL16" height="170">
  &nbsp;&nbsp;
  <img src="docs/images/device_header.png" alt="20-pin header" height="90">
</p>

## Download

Ready-to-run bundles — **no Python needed** — on the
[releases page](https://github.com/MichaelMIL/alientek-dl16/releases/latest):

| | File |
|---|---|
| Linux x86_64 | `atk-dl16-<version>-linux-x64.tar.gz` |
| Windows 10/11 x64 | `atk-dl16-<version>-windows-x64.zip` |
| macOS, Apple silicon (libusb included) | `atk-dl16-<version>-macos-arm64.tar.gz` |
| any OS with Python 3.11+ | `atk_dl16-<version>-py3-none-any.whl` (`pip install …`) |

Unpack, follow `README-<os>.txt` (USB permission on Linux, WinUSB driver on Windows), then:

```bash
atk web --open        # the web analyzer → http://127.0.0.1:8080
atk mcp               # MCP server for Claude Code / Claude Desktop
atk record --help     # command-line recorder
```

Every bundle is built and smoke-tested on its own OS by
[GitHub Actions](.github/workflows/release.yml). The Windows and macOS bundles have not been tried
with the analyzer yet — see [docs/other-platforms.md](docs/other-platforms.md).

## What it does

### Capture

* **1 MS/s – 1 GS/s** (500 MS/s on all 16 channels, 1 GS/s on ≤ 8) with no frame loss;
  sample rate, length, input threshold and recorded channels configurable.
* **Long captures** — streams up to 1 G samples × 16 channels (50 s at 20 MS/s); **RLE**
  hardware compression for quiet signals (up to 2 G samples per channel).
* **Gap-free streaming (roll mode)** — one continuous stream with no sample lost, e.g. 16 channels
  at 20 MS/s for as long as you like.
* **Hardware trigger** — rising / falling / any edge / high / low per channel, with pre-trigger.
* **Continuous and timed runs** — back-to-back captures, or one every N seconds.
* **PWM outputs** — PWM0 / PWM1, 1 Hz – 20 MHz, 5 ns resolution.
* **Status LED** — red not connected · green connected · blue capturing, as with the vendor app.

### Analyse

* **Decoders built in** — UART, SPI, I²C, CAN, 1-Wire, WS2812 (NeoPixel).
* **Protocol library** — every protocol of ATK-Logic's base and upper-layer lists plus
  libsigrokdecode (SWD, USB PD, MIPI DSI, Modbus, DS18B20, 24xx EEPROM, nRF24L01, … 211 when
  installed), searchable, upper layers stacked on their base automatically; **your own decoders**
  in `decoders/` ([guide](docs/custom-decoders.md)).
* **Protocol auto-detection** — point it at a pin or a few and get the protocol with its settings:
  UART baud / format / polarity, CAN bit rate, LIN, DMX512, 1-Wire, WS2812, IR, DHT11, USB PD,
  PWM — and buses with the role of each line (I²C, SPI mode, quad SPI, I²S, TDM, SWD, JTAG, MDIO,
  PS/2, Wiegand), verified by decoding ([docs/autodetect.md](docs/autodetect.md)).
* **Software triggers on any protocol** — keep (or stop at) only captures whose decoded data
  matches: I²C bytes `0x50 10`, an SPI command, a CAN ID, UART text …
* **Web app** — zoom / pan / cursors / measurements, live serial console, glitch filter, waveform
  and data search, capture history, recordings, light / dark themes.
* **Files** — export sigrok `.sr` (PulseView), `.vcd`, `.csv`, raw `.bin` and ATK-Logic's `.atkdl`
  (which ATK-Logic opens); open `.atkdl` sessions from ATK-Logic.

### Automate

* **MCP server** (35 tools) — AI assistants capture, measure, decode, detect protocols, watch a
  serial line and **write new protocol decoders** ("what is CH2 printing?" · "write a decoder for
  the protocol on CH5") — captures show up live in the web app
  ([docs/mcp-server.md](docs/mcp-server.md)).
* **Python library** — driver, analysis, decoders, auto-detection, file formats
  ([docs/python-library.md](docs/python-library.md)).
* **Headless recorder** — `atk record` for long unattended sessions.
* **Test bench** — MicroPython firmware that turns a Wemos D1 mini into a generator for 22
  protocols ([firmware/esp_protocols](firmware/esp_protocols/README.md)).

| Decoded UART | Protocol auto-detection |
|:---:|:---:|
| ![UART zoom](docs/images/webapp_uart_zoom.png) | ![Detect protocols](docs/images/webapp_autodetect.png) |
| **Protocol library: 24xx EEPROM on I²C** | **The same capture in PulseView** |
| ![Protocol library](docs/images/webapp_library.png) | ![PulseView](docs/images/pulseview_sr.png) |
| **Hardware trigger on CH02's falling edge** | **The analyzer's own PWM output, measured** |
| ![Trigger](docs/images/webapp_trigger.png) | ![PWM](docs/images/webapp_pwm.png) |

## Quick start (from source)

```bash
# 1. environment
python3 -m venv myenv && source myenv/bin/activate
pip install -e .                  # → the atk command (or: pip install -r requirements.txt)

# 2. let normal users open the analyzer (once; Linux — Windows / macOS: docs/other-platforms.md)
echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="ffcc", MODE="0666"' \
  | sudo tee /etc/udev/rules.d/99-atk-logic-analyzer.rules
sudo udevadm control --reload-rules && sudo udevadm trigger

# 3a. web app
atk web --open                    # (= python3 -m webapp --open) → http://127.0.0.1:8080

# 3b. or let an AI assistant drive it (Claude Code picks up .mcp.json in this repo)
claude mcp add atk-logic -- "$PWD/myenv/bin/atk" mcp

# 3c. or record from the command line
atk record --uart 2:115200        # prints decoded UART on CH02, saves to data/recordings/
```

```python
# 3d. or use the library
from atk.driver import ATK
from atk import analysis as A, autodetect

with ATK() as dev:
    dev.init()
    cap = dev.capture()
sigs = A.signals_from_capture(cap)
print("".join(a["text"] for a in A.decode_uart(sigs[1], cap.rate, 115200)))
print([c["label"] for c in autodetect.detect(sigs, cap.rate)["best"]])     # what is on the wires
```

For the protocol library install libsigrokdecode (e.g. `sudo apt install libsigrokdecode4` or
PulseView) and/or ATK-Logic; the decoders themselves are not part of this project.

## Documentation

| | |
|---|---|
| [docs/web-app.md](docs/web-app.md) | Web app guide and HTTP API |
| [docs/mcp-server.md](docs/mcp-server.md) | MCP server for AI assistants |
| [docs/python-library.md](docs/python-library.md) | Driver / analysis API, recorder CLI, file formats |
| [docs/autodetect.md](docs/autodetect.md) | Protocol auto-detection: protocols, how each is recognised, results, limits |
| [docs/custom-decoders.md](docs/custom-decoders.md) | Writing your own protocol decoder (by hand or with an AI assistant) |
| [docs/other-platforms.md](docs/other-platforms.md) | Windows and macOS |
| [docs/hardware.md](docs/hardware.md) | The analyzer, its LED, and the D1 mini test bench |
| [docs/protocol.md](docs/protocol.md) | USB protocol reference |
| [docs/reverse-engineering.md](docs/reverse-engineering.md) | How the protocol was reverse-engineered, step by step |
| [docs/hidden-features.md](docs/hidden-features.md) | What the vendor binaries and firmware revealed |
| [Presentation (PDF)](docs/presentation/alientek-dl16-presentation.pdf) | 27 slides: the project, taking control of the device, the MCP server, auto-detection, the protocol library, the test bench |

## How it works, in one picture

![Boot and capture sequence](docs/images/capture_sequence.svg)

* Commands are 510-byte packets or 2048-byte packets made of four 512-byte records whose
  16-bit words interleave into `0a type len payload crc32`.
* After the trigger command the device streams 2048-byte frames: one frame per channel in
  rotation, 1-bit samples, LSB first, closed by an `00 0b` trailer.
* The host must keep ~32 bulk transfers queued, or the device aborts the capture.
* The connect ends with the FPGA sleep command; a wake 0.9 s later keeps it awake (LED green).

Details: [docs/protocol.md](docs/protocol.md).

## Limitations

* Stage / serial (protocol) **hardware** triggers are DL32-only; the software triggers above
  replace them but can miss data between captures (gap-free streaming has no gaps, but no trigger).
* Continuous capture outside roll mode has gaps between captures (~150–200 ms at the defaults).
* Windows and macOS: built and smoke-tested, not yet tried with the analyzer.
* Only hardware version 2 (the DL16 Plus here) is supported; the other version uses different
  USB endpoints.

## Project layout

```
atk/                 Python library — protocol, driver, analysis, auto-detection, protocol library,
                     recordings, atk command (cli.py)
webapp/              web analyzer — server.py (aiohttp backend) + static/ (HTML/CSS/JS)
mcp_server/          MCP server for AI assistants (drives the analyzer via the web app)
decoders/            your own protocol decoders (two examples)
data/                recordings/, vendor_samples/ (ATK-Logic example captures), filtered USB traces
docs/                documentation, presentation, images, image-generation tools
firmware/            D1 mini test bench: esp_protocols/ (22 protocols), esp_hello/ (the original)
packaging/           release bundles (PyInstaller) and release notes
tests/               offline tests (run by CI on every push)
tools/               USB loggers for the vendor app, IRMP build, pcap helpers
legacy/              early reverse-engineering scripts
.github/workflows/   CI tests and the release build
```

## License

[MIT](LICENSE) — covers the code, documentation and the diagrams / screenshots made for this
project. **Not** covered: the product photos `docs/images/device_*.png` (from the ATK-Logic user
manual, © ALIENTEK) and the example captures in `data/vendor_samples/` (from ATK-Logic, see the
license file there).

## Disclaimer

Independent interoperability project, not affiliated with or endorsed by ALIENTEK.
