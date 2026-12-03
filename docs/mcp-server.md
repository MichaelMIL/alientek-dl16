# MCP server — let an AI assistant drive the analyzer

[`mcp_server/server.py`](../mcp_server/server.py) is a [Model Context Protocol](https://modelcontextprotocol.io)
server. It gives AI assistants — Claude Code, Claude Desktop or any MCP client — tools to
configure the acquisition, capture signals, measure them, detect unknown protocols and their settings,
decode UART / SPI / I²C / CAN / 1-Wire / WS2812, watch a serial line, wait for activity, export files and
manage recordings.

Ask things like:

* *"Capture and tell me what's on the analyzer."*
* *"What's the baud rate on CH2, and what is it printing?"*
* *"What protocols are on channels 1–8, and which line is the clock?"*
* *"Watch the UART on channel 2 for 10 seconds."*
* *"Wait until something happens on CH5, I'm about to press the button."*
* *"Measure the frequency and duty cycle on CH3 and export the capture for PulseView."*

---

## How it works

```
AI assistant ──stdio/MCP──► mcp_server/server.py ──HTTP──► webapp/server.py ──USB──► DL16 Plus
                                                       │
                                     browser ◄─────────┘  (web UI shows the same captures live)
```

The MCP server does not open the USB device itself. It uses the web app's backend
([web-app.md](web-app.md)), so:

* the assistant and you share the analyzer — every capture the assistant takes appears
  live in the browser at <http://127.0.0.1:8080>;
* if the backend isn't running, `mcp_server/server.py` **starts it automatically** in the background
  (logging to `data/atk_server.log`) and stops it again when the MCP session ends;
* everything the backend does (boot, fast re-arm, edge-list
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
claude mcp add atk-logic -- "$PWD/myenv/bin/python3" "$PWD/mcp_server/server.py"
```

### Claude Desktop / other clients

Add to the client's MCP configuration (Claude Desktop: `claude_desktop_config.json`), using
absolute paths:

```json
{
  "mcpServers": {
    "atk-logic": {
      "command": "/path/to/alientek-dl16/myenv/bin/python3",
      "args": ["/path/to/alientek-dl16/mcp_server/server.py"]
    }
  }
}
```

### Environment variables

| Variable | Default | Meaning |
|----------|---------|---------|
| `ATK_URL` | `http://127.0.0.1:8080` | backend address |
| `ATK_AUTOSTART` | `1` | `0` = never start the backend; fail if it isn't running |
| `ATK_DEVICE` | first found | USB location of the analyzer for the auto-started backend. For several analyzers, register one MCP server per analyzer with its own `ATK_URL` port and `ATK_DEVICE` |
| `ATK_KEEP_SERVER` | `0` | `1` = leave an auto-started backend running after the session |

---

## Tools

Channels are numbered **1–16** (CH01 = header pin 0). Times are **milliseconds from the
start of the capture**. `capture_id` defaults to the newest capture.

### Device

| Tool | What it does |
|------|--------------|
| `analyzer_status()` | state and the analyzer's LED (red = not connected, green = connected, blue = capturing), firmware, acquisition, recorded channels, hardware trigger, PWM outputs, run statistics, captures in memory, web-UI address |
| `connect_analyzer()` | (re)connect and boot |
| `configure_acquisition(sample_rate_mhz, duration_ms, threshold_v, channels, rle)` | sample rate 1 MHz – 1 GHz, capture length, input threshold, recorded channels (1 GHz ≤ 8), RLE compression (up to 2000 M samples of quiet signals) |
| `set_trigger(conditions, position_percent=10, wait_s=10)` / `clear_trigger()` | hardware trigger, e.g. `{"2": "F"}` = CH02 falling (R, F, C, 1, 0; all must hold) |
| `pwm_start(output, freq_hz, duty_percent)` / `pwm_stop(output)` | drive PWM0 / PWM1 (1 Hz – 20 MHz) |
| `capture(channels=None)` | one capture of all 16 channels + an activity summary |
| `start_continuous(keep, trigger_channels, stop_after, stop_on_activity, interval_s, gapless, match_protocol, match_channels, match_options, match)` | back-to-back captures (or one every `interval_s` seconds) with optional software trigger: `keep="activity"`, or `keep="decoded"` — only captures whose decoded data contains `match` (text, or bytes in a row `0x50 10`) for any protocol: ours (`uart`, `spi`, `i2c`, `can`, `onewire`, `ws2812`) or a protocol-library id, e.g. `match_protocol="i2c", match_channels={"scl": 4, "sda": 3}, match="0x50 10"` |
| `stop_continuous()` | stop a continuous run |
| `wait_for_activity(channels=None, timeout_s=30, mode="auto", pre_trigger_percent=10)` | catch an event you are about to cause: for one channel the analyzer's **hardware trigger** (any edge, exact position); for several channels continuous captures until one has edges |
| `wait_for_uart(channel, text or hex_bytes, baud=115200, timeout_s=30)` | software serial trigger: capture until the UART contains the bytes, report where; hardware start-bit trigger with 10 % pre-trigger. Can miss data between captures |
| `pwm_loopback_test(output=0, channel=3, freq_hz=1000, duty_percent=25)` | self-test with a PWM → channel jumper: drive PWM, capture, measure frequency/duty, PASS/FAIL, restore settings |

### Analysis

| Tool | What it does |
|------|--------------|
| `list_captures(limit=20)` | recent captures: time, gap, active channels |
| `channel_stats(capture_id, channels)` | edges, levels, high fraction, pulse widths, period, frequency, duty, periodicity, UART baud guess |
| `detect_protocols(channels, capture_id, start_ms, end_ms, buses=True)` | what is on which channel, with the settings: single pins (UART baud/format/polarity, LIN, DMX512, MIDI, CAN bit rate, 1-Wire, WS2812, IR, DHT11, USB PD, PWM/clock) and buses with the role of each line (I²C, SPI with CPOL/CPHA, I²S, SWD, JTAG, MDIO, PS/2, Wiegand, UART pairs). Lists confidence, evidence and a preview per result, the matching `decode()` / `sigrok_decode()` call, the alternatives per channel and the idle channels. Default: every channel with activity |
| `decode(protocol, …)` | `protocol="auto"` with `channels=[…]` (default: the channels with activity) detects and decodes in one step, again for every capture with `all_captures=True`; UART (`rx`, `tx`, `baud`, `data_bits`, `parity`, `stop_bits`, `invert`), SPI (`clk`, `mosi`, `miso`, `cs`, `cpol`, `cpha`, `bits`), I²C (`scl`, `sda`), CAN (`line` = CAN_RX, `bitrate`, `sample_point`), 1-Wire `onewire` (`line`, `overdrive`), WS2812 (`line`, `order`); CAN / 1-Wire / WS2812 print one line per frame; `detail=True` lists every item with time; `all_captures=True` decodes everything in memory |
| `uart_monitor(channel, baud, duration_s)` | serial monitor: captures continuously for up to 120 s and returns timestamped lines |
| `read_waveform(capture_id, channels, start_ms, end_ms, width)` | text rendering of the waveform (`‾` high, `_` low, `\|` edge, `#` busy); auto-zooms to activity |
| `find_waveform(conditions, capture_id, start_ms, end_ms, limit)` | places where all conditions hold, e.g. `{"2": "F", "3": "1"}` |
| `set_glitch_filter(width_ns, channels)` | ignore pulses up to this width in all views and decodes (0 = off) |
| `get_edges(channel, capture_id, start_ms, end_ms, limit)` | exact transition times with the interval to the previous edge |
| `measure(channel, time_ms, capture_id)` | level, pulse width, period, frequency and duty at a point |

### Files

| Tool | What it does |
|------|--------------|
| `export_capture(path, fmt, capture_id, all_captures, uart_channel, uart_baud)` | write `.sr` (PulseView), `.atkdl` (ATK-Logic), `samples` (per-change CSV), `.vcd`, decoded `.csv` or raw `.bin` (uint16 LE per sample, bit n = CH n+1); relative paths go to `exports/` |
| `recording(on)` | save every new capture to `data/recordings/` |
| `list_recordings()` / `load_recording(name)` | browse and load saved sessions |
| `copy_channel(from_capture_id, from_channel, to_channel, to_capture_id, align)` | copy a channel from another capture (same rate), e.g. from an opened `.atkdl` file; `align="trigger"` lines up the trigger points |
| `list_sigrok_decoders(search, kind, reload)` | the protocol library (211 decoders: ATK-Logic's base and upper-layer protocols, libsigrokdecode, custom ones from `decoders/`), grouped base / upper layer / custom, with channels, options and the lower layers of each upper-layer protocol; `reload=True` rereads the folders |
| `sigrok_decode(decoders, channels, options, capture_id, start_ms, end_ms, show_bits, limit)` | run a decoder or stack — an upper-layer id alone gets its lower layers (`["eeprom24xx"]` = `["i2c", "eeprom24xx"]`), e.g. `["uart", "modbus"]` with `{"rx": 2}` and `{"baudrate": "9600"}` |
| `read_decoder_source(decoder_id)` | the Python source of any decoder in the library — to learn the format from a similar protocol, or to edit a custom one |
| `create_custom_decoder(decoder_id, pd_py, description, overwrite, test_channels, test_options, capture_id, start_ms, end_ms)` | **write a new protocol decoder** (libsigrokdecode format) into `decoders/`, load it and test it on a capture; syntax or load errors come back with the line number to fix. The docstring holds a template; guide: resource `atk://docs/custom-decoders` |
| `delete_custom_decoder(decoder_id)` | remove a custom decoder (installed ones are never touched) |
| `import_atkdl(path)` | open an ATK-Logic session file and decode it with its stored decoders (vendor examples: `data/vendor_samples/`) |
| `clear_captures()` | empty the in-memory capture list |

### Resources

| URI | Content |
|-----|---------|
| `atk://docs/protocol` | the protocol reference ([protocol.md](protocol.md)) |
| `atk://docs/hardware` | specs, pinout, test setup ([hardware.md](hardware.md)) |
| `atk://docs/custom-decoders` | how to write a protocol decoder ([custom-decoders.md](custom-decoders.md)) |

---

## Live test on hardware

Tested on 2026-11-28 with the analyzer attached and the D1 mini `hello world` test signal on
CH02 (see [hardware.md](hardware.md#test-signal-wemos-d1-mini)), driving `mcp_server/server.py`
through an MCP stdio client exactly as an assistant would. All 18 tools ran without errors.

| Tool | Result |
|------|--------|
| `connect_analyzer` | ready in 7.1 s — includes the vendor power-up init after a reboot |
| `capture` | 0.8 s per call; CH02 78 edges, CH01 idle high, CH03–CH16 idle low |
| `channel_stats` | identified CH02 on its own as *"UART ~115200 baud (idle high)"*, min pulse 8.65 µs |
| `decode` | `hello world`, 13 bytes, 0 errors |
| `read_waveform` | message burst rendered against CH01's flat line |
| `uart_monitor` (6 s) | 8 timestamped `hello world` lines, 500 ms apart — the 4 missing messages fell into gaps between captures (~72 % coverage) |
| `wait_for_activity` | triggered on the first capture containing a message; times out cleanly on an idle channel |
| `start_continuous` / `stop_continuous` | `stop_after=3` stopped by itself; ~0.7 s per capture, 0 errors |
| `recording`, `list_recordings`, `export_capture` | session saved to `data/recordings/`; `.sr` written |

**`capture()`**

```
Capture id 1 (#1) at 17:43:16.411 — 500 ms @ 20 MS/s
Active channels:
  CH02: 78 edges, high 99.9 % · min pulse 8.65 µs · looks like UART ~115200 baud (idle high) · activity 62.595 ms → 63.714 ms
Idle high: CH01
Idle low: CH03, CH04, CH05, CH06, CH07, CH08, CH09, CH10, CH11, CH12, CH13, CH14, CH15, CH16
```

**`uart_monitor(channel=2, baud=115200, duration_s=6)`**

```
UART CH02 @ 115200 baud for 6.0 s — 8 captures, 8 lines
17:43:17.474  hello world
17:43:17.974  hello world
17:43:18.975  hello world
17:43:19.475  hello world
17:43:19.975  hello world
17:43:20.976  hello world
17:43:21.476  hello world
17:43:22.476  hello world
```

**`wait_for_activity(channels=[2], timeout_s=5)`**

```
Triggered.
Capture id 11 (#11) at 17:43:23.479 — 500 ms @ 20 MS/s
Active channels:
  CH02: 78 edges, high 99.9 % · min pulse 8.65 µs · looks like UART ~115200 baud (idle high) · activity 497.570 ms → 498.689 ms
```

### Trigger, channel selection and PWM (live, 2026-11-28)

With a jumper from PWM0 to header pin 2 (CH03):

```
configure_acquisition(duration_ms=100, channels=[1, 2, 3])
set_trigger({"2": "F"}, position_percent=20);  pwm_start(0, 2000, 40)
capture()
  CH02: 78 edges · looks like UART ~115200 baud (idle high) · activity 20.436 ms → 21.555 ms
  CH03: 400 edges, high 40.0 % · periodic 2 kHz, duty 40.0 %
  Idle high: CH01
  Not recorded: CH04 … CH16

pwm_loopback_test(freq_hz=1000,     duty_percent=25)  PASS  1,000.0 Hz / 25.00 %       (20 MS/s)
pwm_loopback_test(freq_hz=1000000,  duty_percent=50)  PASS  1,000,000.0 Hz / 50.00 %   (50 MS/s)
pwm_loopback_test(freq_hz=20000000, duty_percent=50)  PASS  20,000,000.0 Hz / 50.00 %  (1000 MS/s)
pwm_loopback_test(output=1)                           FAIL  no PWM signal on CH03 (PWM1 not wired)

wait_for_activity(channels=[2])   Triggered by the hardware trigger (any edge on CH02, 10 % pre-trigger)
```

The UART message lands at 20.4 ms of the 100 ms capture — the requested 20 % pre-trigger.

### What the live test caught

* **Missing ground.** On the first run the D1 mini was powered from a separate supply with no
  ground wire to the analyzer. The tools still worked, and their output showed the fault:

  | | ground missing | ground connected |
  |---|---|---|
  | CH02 edges per capture | ~5 000 | 78 |
  | shortest pulse | 50 ns (1-sample glitches) | 8.65 µs (one UART bit) |
  | `decode` | 553 bytes, 461 with framing errors, `hello` buried in garbage | `hello world`, 0 errors |
  | CH01 (D1 RX, nothing driving it) | ~4 400 edges of noise | idle high |

  `decode` now prints a warning when most bytes have framing errors (*"wrong baud rate,
  polarity, or a noisy line (check the ground connection)"*).
* **A settings race, fixed:** tools read the status a fixed 0.3 s after changing settings, but the
  device worker applies commands in order (a PWM change alone takes > 0.2 s), so stale values
  could be reported — and restored. Settings changes now wait until the backend confirms them.
* **Two tool bugs, fixed:** `uart_monitor` inherited a `stop_after` limit left over from an
  earlier `start_continuous` call and stopped early; and `uart_monitor`, `wait_for_activity`
  and `stop_continuous` could return before the backend had applied the stop and restored
  settings. Both are covered by the live re-test above.

## Example session (recorded data, no hardware)

The same tools on a saved recording (`load_recording("20261126-233904")`):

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

## RLE and software serial trigger (live, 2026-11-29)

```
configure_acquisition(duration_ms=20000)            error: exceeds the device buffer — rle=True allows more …
configure_acquisition(duration_ms=20000, rle=True)  400,000,000 samples per channel = 20.000 s … RLE on
capture()                                           CH02: 3120 edges · CH03: 40000 edges, 1 kHz, duty 25.0 %   [20.4 s]
wait_for_uart(channel=2, text="world")              Matched b'world' on CH02 at 50.958 ms of the capture        [1.4 s]
wait_for_uart(channel=2, hex_bytes="68 65 6c 6c")   Matched b'hell' on CH02 at 50.531 ms of the capture         [1.5 s]
wait_for_uart(channel=2, text="nothere", timeout_s=4)  not seen on CH02 at 115200 baud within 4 s.
```

`capture` cancels a capture that does not arrive in time (`POST /api/cancel`), so it no longer
blocks the analyzer.

---

## Notes

* **One owner.** The backend owns the USB device. Don't run `python3 -m atk.record` or the legacy scripts
  while it is running.
* **Gaps.** Continuous capture records ~75 % of the time (500 ms windows, ~150–200 ms
  gaps), so `uart_monitor` can miss lines; it marks lines cut by a gap with `⋯`.
* **Acquisition.** `configure_acquisition()` sets the sample rate (1 MHz – 1 GHz), capture
  length and threshold for all later captures; the web UI shows the same settings.
* **Detected decoders and the web UI.** The web UI keeps its decoder list in the browser, so
  `detect_protocols` cannot add decoders there; it prints each result's decoder config
  (0-based channels, the format of `POST /api/captures/{id}/decode`) and the equivalent
  `decode()` call. In the browser, **Decoders → detect…** does the same with *Add decoder*.
* **Testing without hardware.** Start the backend with `--no-connect`, then
  `load_recording("20261128-175432")` — all analysis tools work on recorded data.
