# Documentation

| Document | Contents |
|----------|----------|
| [reverse-engineering.md](reverse-engineering.md) | **How the USB protocol was reverse-engineered** — tools, every phase, dead ends, timeline, open problems |
| [protocol.md](protocol.md) | Protocol reference — endpoints, every command byte-for-byte, responses, boot and capture sequences, stream and sample format |
| [python-library.md](python-library.md) | `atk.driver` / `atk.analysis` API, file formats, `atk/record.py` CLI, other scripts |
| [web-app.md](web-app.md) | The **ATK Logic** web app — usage guide with screenshots, keyboard shortcuts, HTTP/WebSocket API, architecture |
| [mcp-server.md](mcp-server.md) | **MCP server** — let AI assistants (Claude Code, Claude Desktop, …) control the analyzer: setup, tools, example session |
| [hardware.md](hardware.md) | The DL16 Plus (photos, specs, pinout) and the D1 mini test-signal rig (wiring, firmware, flashing) |
| **Presentation** — [PDF](presentation/alientek-dl16-presentation.pdf) · [HTML](presentation/index.html) | 23-slide deck: the repo, how we took control of the device step by step, and the MCP server |

### Presentation

The PDF opens directly on GitHub. The HTML version is the source: open
`docs/presentation/index.html` in a browser (← / → or space to navigate, `F` for full
screen, `#7` in the URL jumps to slide 7). To re-export the PDF after editing:

```bash
google-chrome --headless=new --no-pdf-header-footer \
  --print-to-pdf=docs/presentation/alientek-dl16-presentation.pdf docs/presentation/index.html
```

## Images

| Image | Shows |
|-------|-------|
| [device_top.png](images/device_top.png), [device_usb_side.png](images/device_usb_side.png), [device_header.png](images/device_header.png) | the analyzer (vendor product photos) |
| [wiring.svg](images/wiring.svg) | D1 mini → analyzer wiring |
| [architecture.svg](images/architecture.svg) | software components |
| [capture_sequence.svg](images/capture_sequence.svg) | boot + capture message sequence |
| [command_layout.svg](images/command_layout.svg) | 2048-byte command structure |
| [stream_frame.svg](images/stream_frame.svg) | capture stream / frame format |
| [reader_comparison.svg](images/reader_comparison.svg) | why async USB reads are needed |
| [uart_hello.svg](images/uart_hello.svg) | a real capture decoded bit by bit |
| [pulseview_sr.png](images/pulseview_sr.png) | an exported capture in PulseView |
| `webapp_*.png` | web app screenshots |

### Regenerating images

```bash
source myenv/bin/activate

# diagrams (the UART figure is drawn from data/raw/capture_hello.bin / data/recordings/)
python3 docs/tools/make_diagrams.py

# web-app screenshots: start a server with captures in memory, then
python3 -m webapp --port 8090 --no-connect &
python3 docs/tools/screenshots.py --url http://127.0.0.1:8090 --recording 20261126-233904
# (with the analyzer attached, drop --no-connect so the status shows "ready")

# a window screenshot (e.g. PulseView)
xwininfo -root -tree | grep -i pulseview          # find the window id
xwd -id 0x3000014 -silent | python3 docs/tools/xwd2png.py docs/images/pulseview_sr.png
```

`screenshots.py` drives headless Google Chrome through the DevTools protocol;
`xwd2png.py` converts X11 window dumps without needing ImageMagick or Pillow.
