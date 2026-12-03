# Protocol auto-detection

Design, interface and results of `atk/autodetect.py` (single pin) and `atk/autodetect_bus.py`
(several pins). Use it from the web app (Decoders → **detect…**, the **Auto-detect** decoder type,
right-click on a channel name — [web-app.md](web-app.md)), the MCP server (`detect_protocols`,
`decode(protocol="auto")` — [mcp-server.md](mcp-server.md)) or Python
([python-library.md](python-library.md)).

Goal: point the tool at one pin (or several) and get back *what protocol is on it, with which
settings*, ready to decode. Two modes:

- **Pin mode** — one channel: UART, CAN, 1-Wire, … with baud/bitrate/polarity found automatically.
- **Bus mode** — several channels: find which of them form an I²C / SPI / I²S / SWD / JTAG / … bus
  and which role each channel has (clock, data, chip select, …).

Detection is heuristic (timing features → candidate settings) and then **verified by decoding a
window** with our own decoders where we have them (error-free frames = confidence). Protocols
without an own decoder decode through the sigrok route (`{"type": "sigrok", ...}` in
`run_decoders`), so every detection result is directly usable as a decoder.

## Protocols

### Single pin — `atk/autodetect.py`

| protocol | how it is recognised | decoder config produced |
|---|---|---|
| UART | shortest pulses form a bit grid; snap to standard baud (300 … 12 M, plus odd ones measured); idle level → polarity; try 7/8/9 data bits, none/even/odd parity, 1/2 stop and keep the variant with the fewest framing errors | own `uart` |
| LIN | UART 1–20 kbaud with a break (≥ 13 bit low) followed by sync byte 0x55 | sigrok `lin` |
| DMX512 | 250 kbaud, 2 stop bits, break ≥ 88 µs + mark-after-break | sigrok `dmx512` |
| MIDI | UART at 31 250 baud | sigrok `uart` → `midi` |
| CAN | bit grid at standard bitrates (10 k … 1 M), recessive-high idle, bit stuffing (no runs > 5 bits inside frames), CRC-15 checked by the own decoder | own `can` |
| 1-Wire | reset pulse 480–960 µs low + presence pulse, then 1–15 / 60–120 µs slots | own `onewire` |
| WS2812 | ~1.25 µs period, two high widths (≈0.35 / 0.7 µs), ≥ 50 µs reset low | own `ws2812` |
| IR NEC | 9 ms mark + 4.5 ms space header, 562 µs units (either polarity) | sigrok `ir_nec` |
| IR RC5 | Manchester with 889 µs half-bits, 14-bit frames | sigrok `ir_rc5` |
| IR SIRC | 2.4 ms header, 600 µs units (vendor decoder) | sigrok `ir_sirc` |
| AM230x / DHT11 | ≥ 1 ms (DHT11 18 ms) start low, 80 µs/80 µs response, 40 bits 26/70 µs high | sigrok `am230x` |
| USB PD (BMC) | biphase-mark at ~300 kbit/s: pulse widths ≈ 1.67 / 3.33 µs, preamble | sigrok `usb_power_delivery` |
| Manchester / biphase generic | two pulse widths in 1:2 ratio, not matching any of the above | none (label only) |
| PWM / clock | periodic: frequency, duty; 50 Hz 1–2 ms → "servo" | sigrok `pwm` |
| idle / constant | no or very few edges | none |

### Several pins — `atk/autodetect_bus.py`

First classify each channel (clock: regular edges in bursts; data: changes aligned to another
channel's edges; select: long levels framing a clock's bursts), then try role assignments and
verify by decoding.

| protocol | channels / roles | recognised by | decoder |
|---|---|---|---|
| I²C | SCL, SDA | idle both high, START = SDA falls while SCL high, ACK bits, sane addresses | own `i2c` |
| SPI | CLK, MOSI, MISO, CS (MISO/CS optional) | burst clock; data changes on one clock edge, stable on the other → CPOL/CPHA; CS low (or high) around bursts; word size from burst length | own `spi` |
| Dual / Quad SPI | CLK, CS, IO0–3 | as SPI with 2–4 data lines changing on the same edge | sigrok `spi_dual_quad` (vendor) — optional |
| I²S / TDM | BCLK, WS (LRCLK), SD | continuous BCLK; WS = BCLK/32 or /64 (/n for TDM) at 50 % duty | sigrok `i2s` / `tdm_audio` |
| SWD | SWCLK, SWDIO | burst clock, line reset (≥ 50 clocks with SWDIO high), 0xE79E switch sequence or SWD request bytes (start=1, park=1, parity) | sigrok `swd` |
| JTAG | TCK, TMS, TDI, TDO | clock + TMS sequences that walk the TAP state machine (5× TMS=1 reset) | sigrok `jtag` |
| MDIO | MDC, MDIO | 32 × 1 preamble, ST=01, OP=01/10 | sigrok `mdio` |
| PS/2 | CLK, DATA | 10–16.7 kHz clock in 11-bit bursts, odd parity | sigrok `ps2` |
| Wiegand | D0, D1 | two idle-high lines with ~50 µs low pulses, never both | sigrok `wiegand` |
| UART pair | TX, RX | two UART channels with the same settings → one decoder with rx + tx | own `uart` |

## Interface

All channel indices are **0-based** signal indices (CH01 = 0) inside the library; labels and
evidence text show `CH01`…`CH16`.

```python
# atk/autodetect.py 
def profile(sig: Signal, rate: float, start: int = 0, end: int | None = None) -> dict
    # timing features of one channel: edges, idle_level, min/median pulse, periodic, freq, duty,
    # burst structure …
def detect_channel(sig: Signal, rate: float, ch: int, start=0, end=None) -> list[dict]
    # ranked candidates for a single pin
def detect(signals: list[Signal], rate: float, channels: list[int] | None = None,
           start: int = 0, end: int | None = None, buses: bool = True,
           min_confidence: float = 0.5) -> dict
    # {"channels": {ch: [cand, ...]},    every analysed channel, ranked (may be empty)
    #  "buses": [cand, ...],             from autodetect_bus.detect_buses (if buses and len(channels) > 1)
    #  "best": [cand, ...],              non-overlapping selection: buses with confidence ≥ 0.7
    #                                    claim their channels first, then the best single-pin result
    #                                    per remaining channel
    #  "idle": [ch, ...],                channels without (enough) activity
    #  "ms": float}                      time taken

# atk/autodetect_bus.py 
def detect_buses(signals: list[Signal], rate: float, channels: list[int],
                 start: int = 0, end: int | None = None) -> list[dict]
```

A **candidate** is a plain JSON-able dict:

```python
{"protocol": "uart",                 # short id: uart lin dmx512 midi can onewire ws2812 ir_nec ir_rc5
                                     # ir_sirc am230x usb_pd manchester pwm clock i2c spi qspi i2s tdm
                                     # swd jtag mdio ps2 wiegand
 "label": "UART 115200 8N1",         # human readable, with the found settings
 "confidence": 0.97,                 # 0…1, see below
 "channels": {"rx": 1},              # role → 0-based index
 "params": {"baud": 115200, "data_bits": 8, "parity": "none", "stop_bits": 1, "invert": False},
 "decoder": {"type": "uart", "name": "UART", "ch": {"rx": 1}, "baud": 115200, ...},
                                     # a config run_decoders() accepts as is, or None
 "evidence": "214 frames, 0 framing errors; bit 8.68 µs",
 "preview": "hello world\\r\\n…"}    # optional, ≤ 60 chars of decoded content
```

Confidence: ≥ 0.9 = decoded cleanly with many frames; 0.7–0.9 = decodes with a few errors or few
frames; 0.5–0.7 = timing fits but little to verify; below 0.5 is dropped by `detect()`.
At least 2 frames / transactions for any protocol result. Random noise, a single edge, or a
plain clock must **not** be reported as a protocol (a clock is reported as `clock`/`pwm`).

Performance: look at most at the first ~200 k edges per channel in the window
(`max_edges`), and validate with own decoders on a sub-window. Target: < 2 s for 16 channels of
a default capture (20 MS/s × 500 ms) with a few active channels. Never call the sigrok route
inside detection (650 k edges/s is too slow); it is only the decoder that is produced.

## Integration

- `atk/analysis.run_decoders`: new decoder type `"auto"` — `{"type": "auto", "ch": {"0": 2, "1": 5},
  "name": ...}` (or `"channels": [2, 5]`). Runs `detect()` on those channels, then runs each
  `best` candidate's decoder, rows prefixed `"<name> · <label>"`; with nothing found a single
  annotation "no protocol found" (kind ctrl). So "set a pin for auto-detection" is just adding an
  Auto decoder on that pin, and it re-detects on every capture.
- Web server: `POST /api/captures/{id}/autodetect` body `{channels?: [0-based], start?, end?,
  buses?: true}` → the `detect()` dict (blocking work through `run_blocking`, cached per capture +
  body like `Store.decode`).
- Web UI:
  - decoder dialog: type **Auto-detect** with a channel multi-select (1 pin → pin mode, more →
    bus mode too); shows what was detected; button "Make fixed decoder" replaces it with the
    found decoder(s).
  - **Detect protocols…** dialog (toolbar / Decoders panel button and channel right-click
    "Detect protocol on CH0x"): scans the chosen / visible channels of the current capture, lists
    results (protocol, channels with roles, settings, confidence bar, evidence, preview) with an
    **Add decoder** button per row and "Add all".
- MCP: tool `detect_protocols(channels: list[int] | None, capture_id, add_decoders: bool = False)`
  (1-based channels in the tool, converted), and `decode(protocol="auto", ...)`. Tool count 31 → 32.
- Docs: docs/web-app.md, docs/mcp-server.md, docs/python-library.md, README.md, CLAUDE.md
  (tool count, layout), docs/tools/screenshots.py entries for the new dialog.

## Tests and results

`tests/test_autodetect.py` (single pin, generators in `tests/synth.py`), `tests/test_autodetect_bus.py`
(buses, `tests/synth_bus.py`), `tests/test_autodetect_api.py` (decoder type `auto`, HTTP endpoint,
MCP output). Every protocol in the tables is detected with the right settings in several variants;
noise, idle lines, lone edges, clocks, PWM pairs and unrelated UARTs give no protocol (randomised
sweeps of 450 negative mixtures: no false result ≥ 0.5).

Vendor captures (`data/vendor_samples/`):

| file | detected | confidence |
|---|---|---|
| uart_tx_115200 | UART 115200 8N1 | 0.98 |
| can_500K | CAN 500 kbit/s (the file holds a single frame) | 0.6 |
| eeprom_24c02_i2c | I²C 131 kHz, SCL CH08 / SDA CH07 (as in the file's decoder) | 0.98 |
| spi_flash_w25q128 | SPI mode 3, 8 bit, CS active low; roles as in the file's decoder | ≥ 0.9 |
| swd | SWD, SWCLK CH02 / SWDIO CH01 | ≥ 0.9 |
| rgb_led_ws2812 | WS2812 GRB | 0.98 |
| pwm_10M_30_25 | PWM 10 MHz 30 % | 0.95 |
| AM230x_DHT11 | DHT11 | 0.98 |
| USB_PD | USB PD | 0.98 |
| modbus | UART 9600 8N1, RX + TX pair | 0.92 |

Live (DL16 Plus, 20 MS/s × 500 ms, 16 channels): the D1 mini's `hello world` →
UART 115200 8N1 (0.93) in 5 ms. With the D1 mini's protocol firmware
([firmware/esp_protocols](../firmware/esp_protocols/README.md), 22 protocols on 10 pins in five
scenes) every protocol is found live: I²C, SPI, quad SPI, 1-Wire, WS2812, UART (9600 8E1, 57600
inverted, an RX/TX pair), CAN 125 k / 500 k, LIN, DMX512, MIDI, IR NEC / RC5 / SIRC, DHT11,
USB PD, SWD, JTAG, MDIO, I²S, TDM, PS/2 and Wiegand (`tests/test_esp_protocols.py` checks the
same scene files on the PC). The one recurring ambiguity there: UART 8E1 is sometimes reported
as 9N1 (indistinguishable when the 9th bit is always the parity). Speed: 16 busy channels of a default capture ≈ 0.15–0.2 s,
worst case seen ≈ 0.5 s.

## Limits

- Needs ≥ 3 samples per clock period (buses) and ≈ 4 per bit (UART); a protocol that starts late
  in a busy capture is verified on the first 6000 edges only — give a `start`/`end` window.
- Undecidable from the signals: UART RX vs TX and SPI MOSI vs MISO (heuristics), 8N2 vs 8N1 with
  gaps, continuous 0x55 vs a clock, 7N1 vs 8N1 when every byte has its top bit set.
- CAN must idle recessive-high (our decoder has no invert); IR is expected demodulated (no 38 kHz
  carrier); I²S with silent data, JTAG without a TAP reset in the window, SPI with only one chip
  select reported (others in the evidence), dual-IO SPI shown as plain SPI.
- A single verified frame (CAN, IR, AM230x, USB PD) is reported at 0.6–0.65.
