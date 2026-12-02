# `tests/`

Offline tests: no analyzer needed (`test_interval_export.py` starts its own `--no-connect`
backend on port 8098). Plain scripts, also pytest-compatible.

| Test | Covers |
|------|--------|
| `test_decoders.py` | UART, SPI, I²C, CAN, 1-Wire and WS2812 decoders on synthetic signals, UART on the reference recording |
| `test_interval_export.py` | `.bin` export, the continuous-capture interval (fake device), the HTTP API |

```bash
source myenv/bin/activate
python3 tests/test_decoders.py
python3 tests/test_interval_export.py
```
