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
  - [ ] verify channel alignment when the device memory fills up. Blocked on wiring: needs one
    signal on two channels (second jumper PWM0 → CH04 / pin 3)
- [x] ~~**Roll mode**~~ — DL32 only (manual §5.3.4); not tested on the DL16 Plus.
