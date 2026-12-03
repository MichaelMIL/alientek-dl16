# `tests/`

Offline tests: no analyzer needed (`test_interval_export.py` starts its own `--no-connect`
backend on port 8098). Plain scripts, also pytest-compatible.

| Test | Covers |
|------|--------|
| `test_decoders.py` | UART, SPI, I²C, CAN, 1-Wire and WS2812 decoders on synthetic signals, UART on the reference recording |
| `test_vendor_samples.py` | decoders and the `.atkdl` reader/writer on the vendor's real captures (`data/vendor_samples/`) |
| `test_sigrok.py` | sigrok decoders through `atk.sigrok` on the vendor captures (skipped without libsigrokdecode) |
| `test_interval_export.py` | `.bin` export, the continuous-capture interval (fake device), the HTTP API |
| `test_autodetect_api.py` | decoder type `"auto"` in `run_decoders`, `POST /api/captures/{id}/autodetect` (cache, JSON, errors; own backend on port 8097), the MCP `decode()` call hints |

```bash
source myenv/bin/activate
python3 tests/test_decoders.py
python3 tests/test_interval_export.py
python3 tests/test_autodetect_api.py
python3 tests/test_vendor_samples.py
python3 tests/test_sigrok.py
```
