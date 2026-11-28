# MCP server — let an AI assistant drive the analyzer

[`atk_mcp.py`](../atk_mcp.py) is a [Model Context Protocol](https://modelcontextprotocol.io)
server. It gives AI assistants — Claude Code, Claude Desktop or any MCP client — tools to
capture signals, measure them, decode UART / SPI / I²C, watch a serial line, wait for
activity, export files and manage recordings.

Ask things like:

* *"Capture and tell me what's on the analyzer."*
* *"What's the baud rate on CH2, and what is it printing?"*
* *"Watch the UART on channel 2 for 10 seconds."*
* *"Wait until something happens on CH5, I'm about to press the button."*
* *"Measure the frequency and duty cycle on CH3 and export the capture for PulseView."*

---

## How it works

```
AI assistant ──stdio/MCP──► atk_mcp.py ──HTTP──► atk_server.py ──USB──► DL16 Plus
                                                       │
                                     browser ◄─────────┘  (web UI shows the same captures live)
```

The MCP server does not open the USB device itself. It uses the web app's backend
([web-app.md](web-app.md)), so:

* the assistant and you share the analyzer — every capture the assistant takes appears
  live in the browser at <http://127.0.0.1:8080>;
* if the backend isn't running, `atk_mcp.py` **starts it automatically** in the background
  (logging to `atk_server.log`) and stops it again when the MCP session ends;
* everything the backend does (vendor init after a power cycle, fast re-arm, edge-list
  storage) applies unchanged.

---

## Setup

```bash
source myenv/bin/activate
pip install -r requirements.txt          # includes mcp==2.3.0
```

### Claude Code

The repository contains a project-level [`.mcp.json`](../.mcp.json); start `claude` in the
repository root and approve the **atk-logic** server when asked. Or register it manually
(works from any directory):

```bash
claude mcp add atk-logic -- "$PWD/myenv/bin/python3" "$PWD/atk_mcp.py"
```

### Claude Desktop / other clients

Add to the client's MCP configuration (Claude Desktop: `claude_desktop_config.json`), using
absolute paths:

```json
{
  "mcpServers": {
    "atk-logic": {
      "command": "/path/to/alientek-dl16/myenv/bin/python3",
      "args": ["/path/to/alientek-dl16/atk_mcp.py"]
    }
  }
}
```

### Environment variables

| Variable | Default | Meaning |
|----------|---------|---------|
| `ATK_URL` | `http://127.0.0.1:8080` | backend address |
| `ATK_AUTOSTART` | `1` | `0` = never start the backend; fail if it isn't running |
| `ATK_KEEP_SERVER` | `0` | `1` = leave an auto-started backend running after the session |

---

## Tools

Channels are numbered **1–16** (CH01 = header pin 0). Times are **milliseconds from the
start of the capture**. `capture_id` defaults to the newest capture.

### Device

| Tool | What it does |
|------|--------------|
| `analyzer_status()` | state, firmware, settings, run statistics, captures in memory, web-UI address |
| `connect_analyzer(allow_vendor_init=True)` | (re)connect and boot; runs the vendor init after a power cycle |
| `capture(channels=None)` | one 500 ms capture of all 16 channels + an activity summary |
| `start_continuous(keep, trigger_channels, stop_after, stop_on_activity)` | back-to-back captures with optional software trigger |
| `stop_continuous()` | stop a continuous run |
| `wait_for_activity(channels=None, timeout_s=30)` | software trigger: capture until something happens, then summarise that capture |

### Analysis

| Tool | What it does |
|------|--------------|
| `list_captures(limit=20)` | recent captures: time, gap, active channels |
| `channel_stats(capture_id, channels)` | edges, levels, high fraction, pulse widths, period, frequency, duty, periodicity, UART baud guess |
| `decode(protocol, …)` | UART (`rx`, `tx`, `baud`, `data_bits`, `parity`, `stop_bits`, `invert`), SPI (`clk`, `mosi`, `miso`, `cs`, `cpol`, `cpha`, `bits`), I²C (`scl`, `sda`); `detail=True` lists every item with time; `all_captures=True` decodes everything in memory |
| `uart_monitor(channel, baud, duration_s)` | serial monitor: captures continuously for up to 120 s and returns timestamped lines |
| `read_waveform(capture_id, channels, start_ms, end_ms, width)` | text rendering of the waveform (`‾` high, `_` low, `\|` edge, `#` busy); auto-zooms to activity |
| `get_edges(channel, capture_id, start_ms, end_ms, limit)` | exact transition times with the interval to the previous edge |
| `measure(channel, time_ms, capture_id)` | level, pulse width, period, frequency and duty at a point |

### Files

| Tool | What it does |
|------|--------------|
| `export_capture(path, fmt, capture_id, all_captures, uart_channel, uart_baud)` | write `.sr` (PulseView), `.vcd` or decoded `.csv`; relative paths go to `exports/` |
| `recording(on)` | save every new capture to `recordings/` |
| `list_recordings()` / `load_recording(name)` | browse and load saved sessions |
| `clear_captures()` | empty the in-memory capture list |

### Resources

| URI | Content |
|-----|---------|
| `atk://docs/protocol` | the protocol reference ([protocol.md](protocol.md)) |
| `atk://docs/hardware` | specs, pinout, test setup ([hardware.md](hardware.md)) |

---

## Example session

Real tool output, using the D1 mini `hello world` test signal on CH02
(see [hardware.md](hardware.md#test-signal-wemos-d1-mini)):

**`channel_stats(channels=[1, 2, 3])`**

```
Capture id 8 at 23:39:12.318
CH01: idle HIGH
CH02: 78 edges, high 99.9 % · min pulse 8.65 µs · looks like UART ~115200 baud (idle high) · activity 134.181 ms → 135.300 ms
CH03: idle LOW
```

**`decode(protocol="uart", rx=2, baud=115200)`**

```
── capture id 8 at 23:39:12.318: 13 items
  UART RX (first byte at 134.181 ms):
    hello world
```

**`read_waveform(channels=[1, 2], width=90)`**

```
Capture id 8  134.136 ms → 135.345 ms  (13.43 µs per character)
CH01 ‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾
CH02 ‾‾‾|_||||#|#|||||_||||#_|||||#‾‾||#|___|||#‾||‾#||‾|||||#_|‾#|_||||#_|||‾#|#||__#_#||_|‾‾‾
     134.136 ms                                  134.741 ms                          135.345 ms
```

**`get_edges(channel=2, limit=4)`**

```
CH02, capture id 8, 0 → 500 ms: level at start HIGH, 78 edges (showing first 4)
     134181.15 µs  → LOW
     134215.85 µs  → HIGH  (+34.70 µs)
     134224.55 µs  → LOW   (+8.70 µs)
     134233.20 µs  → HIGH  (+8.65 µs)
```

**`capture()` with the analyzer unplugged** — errors come back as plain messages:

```
Error executing tool capture: analyzer error: analyzer 1a86:ffcc not found (plugged in? udev rule?)
```

---

## Notes

* **One owner.** The backend owns the USB device. Don't run `atk_record.py` or `stream.py`
  while it is running.
* **Gaps.** Continuous capture records ~75 % of the time (500 ms windows, ~150–200 ms
  gaps), so `uart_monitor` can miss lines; it marks lines cut by a gap with `⋯`.
* **Fixed acquisition.** 20 MS/s and 10 M samples per capture — see
  [protocol.md §8](protocol.md#8-unknowns).
* **Testing without hardware.** Start the backend with `--no-connect`, then
  `load_recording("20261126-233904")` — all analysis tools work on recorded data.
