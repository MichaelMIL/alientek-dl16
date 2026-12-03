# ATK Logic Analyzer — Project Context

## Device
- **VID:PID:** 0x1a86:0xffcc ("ATK-Logic-Analyzer" / QinHeng Electronics DL16)
- **Bus:** USB 3, usbmon3
- **Endpoints:** EP 0x02 BULK OUT (commands), EP 0x81 BULK IN (responses)
- **ATK software:** `/opt/apps/atk-logic/ATK-Logic` (Linux), also `.deb` in Downloads

## Project Goal
Reverse-engineer the USB protocol and write a Python driver that boots and captures from the device without the ATK software.

## Environment
- Python venv at `myenv/` — always activate with `source myenv/bin/activate`
- Run scripts with `python3`, not `python`
- udev rule is installed (no root needed). To install on another machine:
  ```bash
  echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="ffcc", MODE="0666"' | sudo tee /etc/udev/rules.d/99-atk-logic-analyzer.rules
  sudo udevadm control --reload-rules && sudo udevadm trigger
  ```

## Layout
| Path | Purpose |
|------|---------|
| `atk/` | **Python library** (deps: numpy, libusb1): `protocol.py` (command payloads, parsers), `driver.py` (`ATK`: init/boot/capture, fast re-arm ≈0.65 s), `analysis.py` (edge lists, stats, decoders, .sr/.vcd/.csv/.bin), `autodetect.py` + `autodetect_bus.py` (protocol auto-detection: single pin / buses → ready decoder configs; decoder type `"auto"`), `atkdl.py` (vendor session files), `sigrok.py` (protocol library: runs libsigrokdecode / ATK-Logic / custom decoders, auto lower layers), `recordings.py` (on-disk format), `record.py` (CLI `python3 -m atk.record`) |
| `webapp/` | **Web viewer**: `server.py` (aiohttp backend, owns the device) + `static/` front end. Run `python3 -m webapp` → http://127.0.0.1:8080 |
| `mcp_server/` + `.mcp.json` | **MCP server** (35 tools), `python3 -m mcp_server`; talks to webapp over HTTP and auto-starts it |
| `data/` | `recordings/` (sessions; clean reference `20261128-175432`), `vendor_samples/` (ATK-Logic example `.atkdl` captures, Apache-2.0), `usb_captures/` (only `*.analyzer.pcapng` tracked — raw traces contain keyboard traffic), `samples/`, `raw/` (big local dumps, gitignored), `exports/` (gitignored) |
| `docs/` | Documentation + presentation + images; `docs/tools/` regenerates images. Keep in sync with code |
| `firmware/esp_protocols/` | D1 mini protocol generator (22 protocols on D0-D8, scenes built on the PC by `build.py --upload /dev/ttyUSB0`, played by `player.py`); `firmware/esp_hello/` = the original hello-world script (`d1mini_backup.bin` is gitignored — may hold Wi-Fi creds). D1 mini = CH340 `/dev/ttyUSB0`; never flash the LOLIN S2 Mini |
| `decoders/` | custom protocol decoders (libsigrokdecode format; searched first; examples `pulse_width`, `text_lines`; docs/custom-decoders.md) |
| `legacy/` | Early scripts (`boot.py`, `capture.py`, `stream.py`, `decode.py`, …) — import each other, run from inside `legacy/` |
| `tools/` | pcap export helpers, usbmon script, `usblog/` (LD_PRELOAD loggers for the vendor app's USB traffic: `atk_usblog.c` writes, `atk_usbtrace.c` everything incl. reads/timing), `irmp/build_irmp.sh` (builds `lib/libirmp.so` for the ir_irmp decoder) |
| `tests/` | offline tests (`python3 tests/test_*.py`, list in tests/README.md; CI runs them) — run after changes |
| `requirements.txt` | Pinned dependencies (`pyproject.toml`: `pip install -e .` gives the commands `atk-web`, `atk-mcp`, `atk-record`) |
| `.github/workflows/tests.yml` | CI: the offline tests on every push |
| `packaging/` + `.github/workflows/release.yml` | release bundles (PyInstaller, `atk` = `atk/cli.py`: web / mcp / record) for Linux, Windows, macOS + wheel; `git tag vX.Y.Z && git push origin vX.Y.Z` publishes a GitHub release (notes in `packaging/release-notes/`). Version: `atk/__init__.py`. Paths: `atk/paths.py` (checkout / bundle folder / per-user dir) |

## Boot Sequence (6 Phases) — from Wireshark analysis
See `docs/protocol.md` for full detail.

```
Phase 1  USB Enumeration       Control EP0    GET_DESCRIPTOR × 7, SET_CONFIGURATION 1
Phase 2  Device Probe          BULK EP0x02    CMD_PROBE (0a 81 0b 00..., 510B) → 12× 0xFF responses
Phase 3  Identity              BULK EP0x81    Device returns: 0a 81 01 61 01 09 02 00...
                                              mode 'a' (app), MCU 19, HW 2, Plus; static
Phase 4  Channel Config        BULK EP0x02    CMD_CFG_0 (0a 87 00 0b) + CMD_CFG_1 (0a 87 01 0b)
                                              → 2 response packets, then 100ms timeout
Phase 5  FPGA Config           BULK EP0x02    2048B upload → capability response (0a 02 10 02 36...)
                                              FW tag "L1" at offset 0x600
Phase 6  Capture Params        BULK EP0x02    CMD_PARAM_EF + CMD_PARAM_C9 (fire-and-forget)
                                              + CMD_START → capability echoed back = ready
Phase 7  Stay awake (LED)      BULK EP0x02    CMD_START is fpgaDormancy: wake (CMD_CFG_1) exactly
                                              ~0.9 s later + again 0.1 s later, else LED turns red
                                              (ATK.boot/_stay_awake; docs/hardware.md "Indicator LED")
```

## Key Protocol Facts
- Only bytes **[0–7]** of 510-byte commands are meaningful — bytes [8–509] are host kernel pointer garbage that the device ignores
- **0xFF × 512** = device not ready, retry
- All device responses are static/identical across sessions **except** byte[8] of CMD_START (`0xF0` vs `0xE0`)
- 510-byte command format: `[0x0A] [class] [channel/sub] [0x0B] [00 00 00 00]`
  - class 0x81 = device-level, 0x87 = channel-level
- 2048-byte command format: `8×00 · 0a · [type, len+1, payload] · 0b · gCRC32 (LE)`, zero-padded to 2048 B and word-interleaved (word 4i+k → offset 0x200·k+2i). gCRC32 = zlib table, init 0, result inverted. Build with `fpga_command()` / decode with `parse_fpga_command()` in atk/protocol.py (docs/protocol.md §3.2)
  - type 0x10 = FPGA config, 0x11 = params (flags/threshold/rate idx/depth/trigger pos), 0x12 = simple trigger, 0x13 = stage trigger, 0x14 = serial trigger, 0x15 = stop, 0x17 = PWM, 0x18 = exit (full re-arm)
  - FPGA commands sent outside the capture sequence (e.g. PWM) need CMD_CFG_1 + 100 ms first, or the device ignores them
- FPGA registers at `0xF4xxxx` with 0x200-byte spacing
- The capability reply to CMD_FPGA (0x10) repeats endlessly — not a sign of a running capture (only non-capability chunks are)
- ATK-Logic sends a second probe with byte 8 = 7 (`CMD_PROBE_7`); bytes ≥ 8 of 510-byte commands are NOT always ignored

## Current State (as of 2026-11-28)
Capture works end to end without the vendor app doing the capture: `atk.driver.ATK` boots,
captures at 1 MS/s–1 GS/s (16 ch up to 500 MS/s, 1 GS/s ≤ 8 ch) with configurable depth, threshold, channels, hardware trigger and PWM (default 20 MS/s × 10 M, re-arm ~0.65 s). Web app (`webapp/server.py`),
recorder (`atk/record.py`) and UART/SPI/I2C/CAN/1-Wire/WS2812 decoders are done. udev rule is installed.
The vendor app is NOT needed (verified after a power cycle); `ATK.init(allow_atk=True)` is only an opt-in fallback.

**Full documentation lives in `docs/`** (README.md at root links it):
`reverse-engineering.md` (history/method), `protocol.md` (reference), `python-library.md`,
`web-app.md`, `hardware.md`. Images in `docs/images/`; regenerate with `docs/tools/`.
Keep these docs updated when the protocol understanding or the tools change.

## Open Tasks
- [x] Command checksum solved (vendor `gCRC32`, see docs/protocol.md §3.2); `0x11` decoded (rate/depth/threshold)
- [x] Simple trigger (0x12), channel selection, 1 GHz, PWM (0x17), no vendor app needed
- [x] Serial (0x14) / stage (0x13) triggers: DL32-only, not available on the DL16 Plus (docs/protocol.md §3.3.1)
- [x] RLE decoded, `capture(rle=True)` (docs/protocol.md §7.5)
- [x] Roll mode (gap-free streaming) works on the DL16 Plus: `ATK.roll()`, web app/MCP gap-free run (docs/protocol.md §7.4)
- [x] RLE + software serial trigger (UART) in library, web app, MCP
- [x] Long streams (rate × ch ≤ 320 MS/s), glitch filter, waveform search
- [x] RLE channel alignment after memory-full: end-aligned (verified)
- [x] Protocol auto-detection, single pin + buses (docs/autodetect.md); decoder type `"auto"`, MCP `detect_protocols` (35 tools)

## Notes
- `usbmon` must be unloaded before running scripts (it steals IN packets): `sudo rmmod usbmon`
- legacy/boot.py has interactive usbmon handler: press `u` to unload, `s` to stop, Enter to continue
- Device address increments each replug (29, 30, 31... observed)
- Wireshark captures are in `data/usb_captures/` as `.pcapng` files; use `pcap_to_json.py` to convert
