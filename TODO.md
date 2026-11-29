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
- [ ] **Software serial trigger** (replacement idea) — hardware-trigger on the start-bit edge,
  decode, keep only captures containing the wanted bytes. Can miss data between captures.
- [x] **RLE capture** — decoded, in the library (`capture(rle=True)`), verified on hardware
  (docs/protocol.md §7.4). Remaining:
  - [ ] web app: RLE switch, allow depth > 218 M, use `signals_from_capture()`
  - [ ] MCP: `rle` in `configure_acquisition`, "truncated" in the summary
  - [ ] verify channel alignment when the device memory fills up (jumper one signal to two channels)
  - [ ] presentation slide + PDF
- [x] ~~**Roll mode**~~ — DL32 only (manual §5.3.4); not tested on the DL16 Plus.

## Integration (after each protocol item)

- [ ] Library: command builder in `atk/protocol.py`, option in `atk/driver.py`
- [ ] Web app: UI controls + `/api/settings` field
- [ ] MCP server: tool parameters / status text
- [ ] Docs: `docs/protocol.md`, `docs/reverse-engineering.md`, screenshots, presentation
