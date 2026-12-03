# ATK DL16 Plus — open driver & web app

[![tests](https://github.com/MichaelMIL/alientek-dl16/actions/workflows/tests.yml/badge.svg)](https://github.com/MichaelMIL/alientek-dl16/actions/workflows/tests.yml)

A reverse-engineered, pure-Python driver for the **ALIENTEK ATK DL16 Plus** 16-channel USB
logic analyzer, plus a browser-based analyzer app built on it.

![ATK Logic web app](docs/images/webapp_overview.png)

<p align="center">
  <img src="docs/images/device_top.png" alt="ATK DL16" height="170">
  &nbsp;&nbsp;
  <img src="docs/images/device_header.png" alt="20-pin header" height="90">
</p>

## What works

* **Capture** at **1 MS/s – 1 GS/s** (500 MS/s on all 16 channels, 1 GS/s on 8) with no frame
  loss — straight from Python over libusb. Sample rate, capture length (streams up to
  1 G samples × 16 channels = 50 s at 20 MS/s), input threshold and recorded channels are configurable.
* **Glitch filter and waveform search** — drop short pulses per channel; find edge / level
  combinations across channels.
* **RLE captures** — hardware compression for long captures of quiet signals (20 s × 16 channels at
  20 MS/s verified lossless; up to 2 G samples per channel).
* **Hardware trigger** — rising / falling / any edge / high / low per channel, with pre-trigger.
* **PWM outputs** — PWM0 / PWM1, 1 Hz – 20 MHz, 5 ns resolution (verified up to 20 MHz).
* **Gap-free streaming (roll mode)** — one continuous stream with no sample lost, e.g. 16 channels
  at 20 MS/s for as long as you like (works on the DL16 Plus with FPGA firmware 222).
* **Continuous capture** — back-to-back captures (at the default 20 MS/s × 500 ms: every
  ~0.65 s, ~72–77 % time coverage).
* **Decoders** — UART, SPI, I²C, CAN, 1-Wire, WS2812 (NeoPixel) built in, plus a **protocol
  library of 200+ decoders**: every protocol of ATK-Logic's base and upper-layer lists (SWD, USB PD,
  MIPI DSI, Modbus, DS18B20, 24xx EEPROM, nRF24L01, …) when ATK-Logic or libsigrokdecode is
  installed, searchable, with upper layers stacked on their base automatically — and your own
  decoders from `decoders/` ([custom-decoders.md](docs/custom-decoders.md)), which an AI assistant
  can also write for you through the MCP server (`create_custom_decoder`).
* **Protocol auto-detection** — point it at a pin (or a few) and get the protocol with its
  settings: UART baud/format/polarity, CAN bit rate, 1-Wire, WS2812, IR, DHT11, USB PD, PWM, and
  buses with the role of each line (I²C, SPI mode, SWD, JTAG, I²S, …), verified by decoding and
  ready to add as a decoder — in the web app (**Decoders → detect…**, Auto-detect decoder), the
  library (`atk.autodetect`) and the MCP server (`detect_protocols`) — [docs/autodetect.md](docs/autodetect.md).
* **Timed runs and export** — continuous capture every N seconds; export to sigrok `.sr`, VCD,
  CSV (decoded data), raw binary (`.bin`, 16-bit samples) or the vendor's `.atkdl`; open `.atkdl`
  sessions from ATK-Logic (examples in `data/vendor_samples/`).
* **Software triggers on any protocol** — keep (or stop at) only the captures whose decoded data
  matches, e.g. I²C bytes `0x50 10`, an SPI command, a CAN ID or UART text, with any decoder.
* **Web app** — waveform viewer with zoom/pan/cursors/measurements, live serial console,
  capture history, software trigger, recording to disk, search, light/dark themes.
* **Export** — sigrok `.sr` (PulseView), `.vcd` (with real timing across captures), `.csv`.
* **Headless recorder** — `atk/record.py` for long unattended sessions.
* **MCP server** — `mcp_server/server.py` lets AI assistants capture, measure and decode
  ("what is CH2 printing?") — captures show up live in the web app. All tools tested
  live on the hardware ([results](docs/mcp-server.md#live-test-on-hardware)).
* **Protocol documentation** — every command, response and stream field written down.

| Decoded UART in the web app | The same capture in PulseView |
|:---:|:---:|
| ![UART zoom](docs/images/webapp_uart_zoom.png) | ![PulseView](docs/images/pulseview_sr.png) |
| **Hardware trigger on CH02's falling edge** | **The analyzer's own PWM output, measured** |
| ![Trigger](docs/images/webapp_trigger.png) | ![PWM](docs/images/webapp_pwm.png) |
| ![Settings with RLE and UART match](docs/images/webapp_settings.png) | ![20 s RLE capture](docs/images/webapp_rle.png) |

## Download

Ready-to-run bundles for **Linux, Windows and macOS** (no Python needed) and a Python wheel are on
the [releases page](https://github.com/MichaelMIL/alientek-dl16/releases/latest): unpack, follow
`README-<os>.txt` (USB permissions / driver), then `atk web --open`. Windows and macOS builds are
smoke-tested on their OS but not yet with the analyzer — see
[docs/other-platforms.md](docs/other-platforms.md).

## Quick start (from source)

```bash
# 1. environment
python3 -m venv myenv && source myenv/bin/activate
pip install -e .                         # (or: pip install -r requirements.txt for the pinned set)
                                         # → commands atk-web, atk-mcp, atk-record

# 2. let normal users open the analyzer (once; Linux — Windows / macOS: docs/other-platforms.md)
echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="ffcc", MODE="0666"' \
  | sudo tee /etc/udev/rules.d/99-atk-logic-analyzer.rules
sudo udevadm control --reload-rules && sudo udevadm trigger

# 3a. web app
atk-web --open                           # (= python3 -m webapp --open) → http://127.0.0.1:8080

# 3b. or let an AI assistant drive it (Claude Code picks up .mcp.json in this repo)
claude mcp add atk-logic -- "$PWD/myenv/bin/python3" "$PWD/mcp_server/server.py"

# 3c. or record from the command line
python3 -m atk.record --uart 2:115200        # prints decoded UART on CH02, saves to data/recordings/
```

```python
# 3d. or use the library
from atk.driver import ATK
from atk import analysis as A

with ATK() as dev:
    dev.init()
    cap = dev.capture()
sigs = A.signals_from_packed(cap.packed)
print("".join(a["text"] for a in A.decode_uart(sigs[1], cap.rate, 115200)))
```

**No vendor software needed** — the driver boots the analyzer directly, including after a
power cycle.

## Documentation

| | |
|---|---|
| [docs/reverse-engineering.md](docs/reverse-engineering.md) | How the protocol was reverse-engineered, step by step |
| [docs/protocol.md](docs/protocol.md) | Protocol reference |
| [docs/python-library.md](docs/python-library.md) | Driver / analysis API, recorder CLI, file formats |
| [docs/web-app.md](docs/web-app.md) | Web app guide and API |
| [docs/mcp-server.md](docs/mcp-server.md) | MCP server for AI assistants |
| [docs/autodetect.md](docs/autodetect.md) | Protocol auto-detection: protocols, how each is recognised, results, limits |
| [docs/custom-decoders.md](docs/custom-decoders.md) | Writing your own protocol decoder for the protocol library |
| [docs/other-platforms.md](docs/other-platforms.md) | Windows and macOS setup (untested) |
| [docs/hardware.md](docs/hardware.md) | The analyzer and the D1 mini test rig |
| [Presentation (PDF)](docs/presentation/alientek-dl16-presentation.pdf) | 27 slides: the project, how we took control of the device, the MCP server, protocol auto-detection, the protocol library and the D1 mini test bench |

## How it works, in one picture

![Boot and capture sequence](docs/images/capture_sequence.svg)

* Commands are 510-byte packets or 2048-byte packets made of four 512-byte records whose
  16-bit words interleave into `0a type len payload crc32`.
* After the trigger command the device streams 2048-byte frames: one frame per channel in
  rotation, 1-bit samples, LSB first, closed by an `00 0b` trailer.
* The host must keep ~32 bulk transfers queued, or the device aborts the capture.

Details: [docs/protocol.md](docs/protocol.md).

## Limitations

* Stage/serial (protocol) triggers are DL32-only features. A software serial trigger
  (UART) replaces the former but can miss data between captures.
* Continuous capture has gaps between captures (~150–200 ms at the default settings).

## Project layout

```
atk/                 Python library — protocol, driver, analysis, recordings, recorder CLI
webapp/              web viewer — server.py (aiohttp backend) + static/ (HTML/CSS/JS)
mcp_server/          MCP server for AI assistants (drives the analyzer via webapp)
.mcp.json            registers mcp_server with Claude Code in this repo
data/                recordings/, filtered USB traces, samples (big raw dumps: data/raw/, gitignored)
docs/                documentation, presentation, images, image-generation tools
firmware/            MicroPython test signal for a Wemos D1 mini
legacy/              early reverse-engineering scripts (boot.py, capture.py, stream.py, …)
tools/               Wireshark/pcap export helpers
tests/               offline tests: decoders, interval, binary export, auto-detection
```

Each directory has its own README.

## License

[MIT](LICENSE) — covers the code, documentation and the diagrams/screenshots made for this
project. **Not** covered: the three product photos `docs/images/device_*.png`, which are
from the ATK-Logic user manual and remain © ALIENTEK.

## Disclaimer

Independent interoperability project, not affiliated with or endorsed by ALIENTEK.
