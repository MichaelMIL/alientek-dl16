# TODO

Open work on the ATK DL16 Plus tooling. Everything else (capture 1 MS/s–1 GS/s, depth,
threshold, channel selection, simple hardware trigger, PWM, no vendor app needed, web app,
MCP server) is done — see [README.md](README.md) and [docs/](docs/).

Method for all of these: log what ATK-Logic sends with the LD_PRELOAD shim in
[tools/usblog](tools/usblog/) while changing one setting at a time, then decode the
2048-byte commands with `atk.protocol.parse_fpga_command()`.

## Protocol

- [x] ~~**Serial trigger (0x14)**~~ and ~~**stage trigger (0x13)**~~ — **not available on the
  DL16 Plus**: the vendor app and manual (§5.12) restrict advanced triggers to the DL32 series.
  0x14 is decoded and was tested live, it never fires — see docs/protocol.md §3.3.1.
  0x13 was not tested, it sits behind the same gate.
- [x] **Software serial trigger** (UART 8N1) — `analysis.find_uart`, web app *UART match*, MCP
  `wait_for_uart`. Can miss data between captures.
- [x] **RLE capture** — library, web app, MCP, docs, presentation (docs/protocol.md §7.4)
  - [x] channel alignment when the device memory fills up: aligned at the end, verified
    2026-12-02 (docs/protocol.md §7.4)
- [x] ~~**Roll mode**~~ — DL32 only (manual §5.3.4); not tested on the DL16 Plus.

## From the second binary pass (docs/hidden-features.md §6–7)

- [x] **`.atkdl` import** — read vendor session files (zip of packed 1 MB sample blocks,
  `channel.ini`, `set.ini`) into our viewer: library loader, web app (Recordings → open file),
  MCP `import_atkdl`
- [x] **Vendor test captures in the repo** — copy `/opt/apps/atk-logic/test/*.atkdl` into a new
  directory `data/vendor_samples/` (with a README: source, what each file contains, sample rate,
  channels, which decoder applies). The largest files are 5.4 MB (SWD) and 1.3 MB (MIPI DSI)
- [x] **Decoder tests on vendor captures** — run UART, I²C, SPI, CAN and WS2812 on
  `data/vendor_samples/*.atkdl`. Take baud rates etc. from the decoder JSON inside each file
  (Modbus failed only because 115200 was guessed)
- [x] **`.atkdl` export** — write captures in the vendor format (round trip tested; not yet
  opened in ATK-Logic itself)
- [x] **Device overflow** — the end frame's status byte is `01` on a memory overflow; the driver
  reports "device memory overflow". Found on the way: buffered captures can be much longer
  (the device keeps sending while it records), limits raised and verified (docs/protocol.md §7)
- [x] **Several analyzers** — `ATK(device="3-9")` / `list_devices()`, web app `--device` /
  `--list-devices`, `$ATK_DEVICE` for the MCP server; one backend per analyzer (tested with one
  analyzer: selection, wrong location, default)
- [x] **sigrok decoders** — `atk/sigrok.py` runs installed libsigrokdecode decoders (pure-Python
  stand-in for its `sigrokdecode` module), stacks included; web app (decoder dialog), MCP
  (`list_sigrok_decoders`, `sigrok_decode`), `.atkdl` import; ≈ 650 k edges/s
- [ ] **Other hardware version** (OUT endpoint `0x01`, interrupt transfers; HW 1 without PWM) —
  blocked: needs such a unit
- [x] ~~**Firmware update**~~ — not planned: unsigned images over plain HTTP, and a failed update
  can brick the device (see docs/hidden-features.md §7)

## From the third binary pass (docs/hidden-features.md §8)

- [x] **ATK-Logic's decoders** — `atk.sigrok` also loads the 85 extra decoders (MIPI DSI, SDIO, …)
  from the vendor folder, after the standard ones
- [x] ~~**Older `.atkdl` variant**~~ — there is none: the `key=value` keys are in the root
  `channel.ini` (rate in kHz, pre-trigger, decoder ids, dates). Now read, and written by our export
  (the vendor app probably needs it to open our files; still not opened in ATK-Logic itself)
- [x] **Per-sample CSV export** — ATK-Logic's layout, one row per change (web app, MCP `samples`)
- [x] **Import one channel from another session** — copy a channel between captures of the same
  rate, aligned at the start or at the triggers (web app Recordings dialog, MCP `copy_channel`)

## From the firmware images (docs/hidden-features.md §9)

- [ ] **Roll mode on the DL16 Plus** — FPGA 222 added it ("Support roll mode") and ATK-Logic no
  longer hides it for the DL16: try the second `0x12` trailer byte = 1 (collect type 3, buffer off)
  and decode the stream it sends
- [ ] **What sleep (`0a 87 00`) does besides the LED** — test on hardware: does it stop running
  PWM outputs, do captures work without a wake first, are settings kept (the firmware images can't
  answer it: MCU encrypted, FPGA bitstream unreadable)
