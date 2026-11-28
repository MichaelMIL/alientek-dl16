# TODO

Open work on the ATK DL16 Plus tooling. Everything else (capture 1 MS/s–1 GS/s, depth,
threshold, channel selection, simple hardware trigger, PWM, no vendor app needed, web app,
MCP server) is done — see [README.md](README.md) and [docs/](docs/).

Method for all of these: log what ATK-Logic sends with the LD_PRELOAD shim in
[tools/usblog](tools/usblog/) while changing one setting at a time, then decode the
2048-byte commands with `atk.protocol.parse_fpga_command()`.

## Protocol

- [ ] **Serial trigger (0x14)** — hardware trigger on a UART / I2C / SPI byte pattern
  (e.g. fire exactly on the `h` of the D1 mini's "hello world"). Today serial patterns can
  only be searched in software after a capture.
- [ ] **Stage trigger (0x13)** — multi-stage trigger: fire only after a sequence of
  conditions (ATK-Logic's advanced trigger).
- [ ] **RLE capture** — the flag bit is known (`0x40` in the `0x11` flags byte), the
  compressed stream format is not. Would allow much longer captures of slow signals.
- [ ] **Roll mode** — continuous scrolling acquisition instead of repeated captures
  (current re-arm leaves ~0.2 s gaps).

## Integration (after each protocol item)

- [ ] Library: command builder in `atk/protocol.py`, option in `atk/driver.py`
- [ ] Web app: UI controls + `/api/settings` field
- [ ] MCP server: tool parameters / status text
- [ ] Docs: `docs/protocol.md`, `docs/reverse-engineering.md`, screenshots, presentation
