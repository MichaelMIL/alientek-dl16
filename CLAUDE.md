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
| `atk/` | **Python library** (deps: numpy, libusb1): `protocol.py` (command payloads, parsers), `driver.py` (`ATK`: init/boot/capture, fast re-arm ≈0.65 s), `analysis.py` (edge lists, stats, UART/SPI/I2C, .sr/.vcd/.csv), `recordings.py` (on-disk format), `record.py` (CLI `python3 -m atk.record`) |
| `webapp/` | **Web viewer**: `server.py` (aiohttp backend, owns the device) + `static/` front end. Run `python3 -m webapp` → http://127.0.0.1:8080 |
| `mcp_server/` + `.mcp.json` | **MCP server** (19 tools), `python3 -m mcp_server`; talks to webapp over HTTP and auto-starts it |
| `data/` | `recordings/` (sessions; clean reference `20261128-175432`), `usb_captures/` (only `*.analyzer.pcapng` tracked — raw traces contain keyboard traffic), `samples/`, `raw/` (big local dumps, gitignored), `exports/` (gitignored) |
| `docs/` | Documentation + presentation + images; `docs/tools/` regenerates images. Keep in sync with code |
| `firmware/esp_hello/` | MicroPython test signal for the D1 mini (`d1mini_backup.bin` here is gitignored — may hold Wi-Fi creds) |
| `legacy/` | Early scripts (`boot.py`, `capture.py`, `stream.py`, `decode.py`, …) — import each other, run from inside `legacy/` |
| `tools/` | pcap export helpers, usbmon script |
| `requirements.txt` | Pinned dependencies |

## Boot Sequence (6 Phases) — from Wireshark analysis
See `boot_sequence.md` for full detail.

```
Phase 1  USB Enumeration       Control EP0    GET_DESCRIPTOR × 7, SET_CONFIGURATION 1
Phase 2  Device Probe          BULK EP0x02    CMD_PROBE (0a 81 0b 00..., 510B) → 12× 0xFF responses
Phase 3  Identity              BULK EP0x81    Device returns: 0a 81 01 61 01 09 02 00...
                                              Revision='a', FW=9.2, static across sessions
Phase 4  Channel Config        BULK EP0x02    CMD_CFG_0 (0a 87 00 0b) + CMD_CFG_1 (0a 87 01 0b)
                                              → 2 response packets, then 100ms timeout
Phase 5  FPGA Config           BULK EP0x02    2048B upload → capability response (0a 02 10 02 36...)
                                              FW tag "L1" at offset 0x600
Phase 6  Capture Params        BULK EP0x02    CMD_PARAM_EF + CMD_PARAM_C9 (fire-and-forget)
                                              + CMD_START → capability echoed back = ready
```

## Key Protocol Facts
- Only bytes **[0–7]** of 510-byte commands are meaningful — bytes [8–509] are host kernel pointer garbage that the device ignores
- **0xFF × 512** = device not ready, retry
- All device responses are static/identical across sessions **except** byte[8] of CMD_START (`0xF0` vs `0xE0`)
- 510-byte command format: `[0x0A] [class] [channel/sub] [0x0B] [00 00 00 00]`
  - class 0x81 = device-level, 0x87 = channel-level
- 2048-byte command format: **four 512-byte records** (at 0x000/0x200/0x400/0x600), each `[00 00]` + up to 6 payload bytes + zeros. Record 0 = `[0x0A] [type] [params...]`; records 1–3 carry more params/checksum and must NOT be zero-filled (use `_cmd2048()` in atk/protocol.py; exact values there)
  - type 0x10 = FPGA config, 0x17 = capture parameter, 0x11 = sample rate/depth, 0x12 = trigger (starts 16KB stream), 0x15 = stop, 0x18 = re-arm param
- FPGA registers at `0xF4xxxx` with 0x200-byte spacing

## Current State (as of 2026-11-28)
Capture works end to end without the vendor app doing the capture: `atk.driver.ATK` boots,
captures 16 ch at 1–500 MS/s with configurable depth and threshold (default 20 MS/s × 10 M, re-arm ~0.65 s). Web app (`webapp/server.py`),
recorder (`atk/record.py`) and UART/SPI/I2C decoders are done. udev rule is installed.
The vendor app is still launched + SIGKILLed once per power-up to initialise the FPGA
(automatic in `ATK.init()`).

**Full documentation lives in `docs/`** (README.md at root links it):
`reverse-engineering.md` (history/method), `protocol.md` (reference), `python-library.md`,
`web-app.md`, `hardware.md`. Images in `docs/images/`; regenerate with `docs/tools/`.
Keep these docs updated when the protocol understanding or the tools change.

## Open Tasks
- [x] Command checksum solved (vendor `gCRC32`, see docs/protocol.md §3.2); `0x11` decoded (rate/depth/threshold)
- [ ] Decode trigger command 0x12 (SimpleTrigger/StageTrigger/SerialTrigger in the vendor binary — it is NOT stripped, use `nm -C`/objdump)
- [ ] Explore buffer mode (up to 500 MS/s), thresholds, PWM outputs
- [ ] Find what the vendor init uploads, to drop the ATK-Logic dependency

## Notes
- `usbmon` must be unloaded before running scripts (it steals IN packets): `sudo rmmod usbmon`
- legacy/boot.py has interactive usbmon handler: press `u` to unload, `s` to stop, Enter to continue
- Device address increments each replug (29, 30, 31... observed)
- Wireshark captures are in `data/usb_captures/` as `.pcapng` files; use `pcap_to_json.py` to convert
