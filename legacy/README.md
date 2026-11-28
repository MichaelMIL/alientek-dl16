# `legacy/` — early reverse-engineering scripts

Kept for history; superseded by the [`atk`](../atk) library. They import each other
(`boot.py` is the shared module), so run them from this directory:

```bash
cd legacy && python3 boot.py --no-wait
```

| File | What it was |
|------|-------------|
| `boot.py` | First working boot sequence (pyusb), verbose packet log |
| `capture.py` | First end-to-end capture attempt (synchronous reads — stalls after 48 KB) |
| `stream.py` | First async (libusb1) capture to a raw `.bin` |
| `decode.py` | Raw `.bin` → per-channel stats, UART decode, `.vcd` / `.sr` |
| `test_boot.py`, `usb_connect.py`, `start_seq.py`, `get_chunk.py`, `test_endpoints.py`, `diag.py` | connection tests, command replay, libusb diagnostics |
| `boot_sequence.md`, `boot_no_wait.md`, `boot_working/` | early notes and an archived boot script |

The story of these scripts is in [docs/reverse-engineering.md](../docs/reverse-engineering.md).
