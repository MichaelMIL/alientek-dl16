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
- [x] **RLE capture** — library, web app, MCP, docs, presentation (docs/protocol.md §7.5)
  - [x] channel alignment when the device memory fills up: aligned at the end, verified
    2026-12-02 (docs/protocol.md §7.5)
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
- [x] **`.atkdl` export** — write captures in the vendor format (round trip tested; opens in
  ATK-Logic with channel names and waveforms, checked 2026-12-03:
  docs/images/atkdl_in_atk_logic.png)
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
  (ATK-Logic opens our files, checked 2026-12-03)
- [x] **Per-sample CSV export** — ATK-Logic's layout, one row per change (web app, MCP `samples`)
- [x] **Import one channel from another session** — copy a channel between captures of the same
  rate, aligned at the start or at the triggers (web app Recordings dialog, MCP `copy_channel`)

## From the firmware images (docs/hidden-features.md §9)

- [x] **Roll mode on the DL16 Plus** — works: second `0x12` trailer byte = 1 streams until STOP.
  `ATK.roll()`, web app / MCP "gap-free continuous run" (verified 10 s × 16 ch at 20 MS/s, no loss)
- [x] **What sleep does** — tested: asleep the analyzer does not capture (0 data frames); the PWM
  configuration survives sleep/wake; captures always wake it first

## Protocol auto-detection (docs/autodetect.md)

- [x] **Pin mode** — UART (baud, format, polarity), LIN, DMX512, MIDI, CAN, 1-Wire, WS2812,
  IR NEC/RC5/SIRC, DHT11/AM230x, USB PD, Manchester, PWM/clock/servo (`atk/autodetect.py`)
- [x] **Bus mode** — I²C, SPI (mode, word size, CS), QSPI, I²S/TDM, SWD, JTAG, MDIO, PS/2, Wiegand,
  UART pairs (`atk/autodetect_bus.py`)
- [x] Web app (Detect protocols dialog, Auto-detect decoder, channel right-click), MCP
  `detect_protocols` / `decode(protocol="auto")`; all vendor samples detected
