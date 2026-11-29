# `webapp/` — web viewer

Browser-based logic analyzer built on the [`atk`](../atk) library: single and continuous
capture at 1 MS/s – 1 GS/s, per-channel hardware trigger, UART match trigger, RLE long captures, channel selection, PWM outputs,
UART/SPI/I²C decoders, live serial console, measurements, recording and export.

| Path | Purpose |
|------|---------|
| `server.py` | aiohttp backend: owns the device (worker thread), REST API + WebSocket |
| `static/` | front end — `index.html`, `style.css`, `app.js` (no build step) |

```bash
python3 -m webapp --open          # → http://127.0.0.1:8080
python3 webapp/server.py --open   # same, by path
```

The [MCP server](../mcp_server) drives the analyzer through this backend's API.
Guide, screenshots and API reference: [docs/web-app.md](../docs/web-app.md).
