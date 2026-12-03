# Python library

The library lives in [`atk/`](../atk). It depends only on `numpy` and `libusb1`; the
[web viewer](web-app.md) (`webapp/`) and the [MCP server](mcp-server.md) (`mcp_server/`)
are separate packages built on top of it.

| Module | What it does |
|--------|--------------|
| [`atk/protocol.py`](../atk/protocol.py) | The protocol constants: every command payload (verbatim from vendor traces) and response parsers. |
| [`atk/driver.py`](../atk/driver.py) | Talks to the analyzer: power-up init, boot, capture, re-arm. One `libusb1` handle, async streaming. |
| [`atk/analysis.py`](../atk/analysis.py) | Works on captured data: edge lists, waveform summaries, measurements, UART/SPI/I²C/CAN/1-Wire/WS2812 decoders, `.sr` / `.vcd` / `.csv` export. No USB dependency. |
| [`atk/autodetect.py`](../atk/autodetect.py), [`atk/autodetect_bus.py`](../atk/autodetect_bus.py) | [Protocol auto-detection](#protocol-auto-detection-atkautodetect): what is on a pin (UART baud/format, CAN bit rate, 1-Wire, WS2812, IR, …) and which channels form a bus (I²C, SPI, SWD, …), with the settings as a ready decoder config. |
| [`atk/recordings.py`](../atk/recordings.py) | Capture container and the on-disk recording format. |
| [`atk/record.py`](../atk/record.py) | The [headless recorder](#atkrecord--headless-recorder) CLI. |

Run code from the repository root (or put it on `PYTHONPATH`) so `import atk` resolves.

![Software architecture](images/architecture.svg)

---

## Installation

```bash
cd alientek
python3 -m venv myenv
source myenv/bin/activate
pip install -r requirements.txt
```

* **libusb** must be installed (`sudo apt install libusb-1.0-0`, usually already present).
* Install the **udev rule** from [protocol.md §1](protocol.md#1-usb-identity) so no root is
  needed.
* No vendor software is needed (an optional fallback can launch ATK-Logic if it is installed).
* Only **one process** can own the analyzer at a time: stop the web server before running
  scripts, and vice versa.

---

## Quick start

```python
from atk.driver import ATK
from atk import analysis as A

with ATK() as dev:
    dev.init()                  # boots; runs ATK-Logic once if the device was power-cycled
    cap = dev.capture()         # default: 10 M samples per channel at 20 MS/s = 500 ms
    # or e.g. dev.capture(sample_rate=100_000_000, depth=60_000_000)   # 600 ms at 100 MS/s

sigs = A.signals_from_packed(cap.packed)          # 16 × Signal (edge lists)
for ch, s in enumerate(sigs):
    if s.nedges:
        print(f"CH{ch + 1:02d}: {s.nedges} edges, high {s.high_fraction():.1%}")

for a in A.decode_uart(sigs[1], cap.rate, baud=115200):
    print(a["text"], end="")    # → hello world\r\n
```

Continuous capture is just a loop — each `capture()` re-arms the device:

```python
with ATK(verbose=False) as dev:
    dev.init()
    while True:
        cap = dev.capture()                       # ≈ 0.65 s per iteration
        sigs = A.signals_from_packed(cap.packed)
        text = "".join(a["text"] for a in A.decode_uart(sigs[1], cap.rate, 115200))
        print(cap.t_start, text)
```

---

## `atk.driver` reference

### Constants

| Name | Value | Meaning |
|------|-------|---------|
| `VID`, `PID` | `0x1a86`, `0xffcc` | USB IDs |
| `SAMPLE_RATE` | `20_000_000` | samples per second per channel |
| `DEPTH` | `10_000_000` | samples per channel per capture (500 ms) |
| `NCH` | `16` | channels |
| `DATA_FRAMES` | `9856` | data frames in a complete capture |
| `XFER` | `16384` | bytes per bulk IN transfer |

### `class ATK(n_urbs=32, verbose=True, rearm="fast", cfg1=True, drain_ms=30, depth=10_000_000, sample_rate=20_000_000, threshold_v=1.6, device=None)`

| Parameter | Meaning |
|-----------|---------|
| `n_urbs` | number of async 16 KB IN transfers kept queued while streaming |
| `verbose` | print each command sent |
| `rearm` | `"fast"` — after a capture only send STOP (~0.65 s/capture). `"full"` — replay the vendor's re-arm sequence (~3.5 s/capture) |
| `cfg1` | send `CMD_CFG_1` before each capture, like the vendor app |
| `drain_ms` | read timeout used while draining responses |
| `depth` | default samples per channel per capture (rounded up to a multiple of 8) |
| `sample_rate` | default rate in Hz — one of `atk.protocol.SAMPLE_RATES`: 1, 2, 4, 5, 10, 20, 25, 40, 50, 100, 200, 250, 500 MHz (all 16 channels) |
| `threshold_v` | input threshold in volts, −5 … +5 |
| `device` | USB location (`"3-9"`) of the analyzer to open when several are plugged in; default `$ATK_DEVICE` or the first one. `atk.driver.list_devices()` lists them; `dev.location` is the one opened |

Use it as a context manager (`with ATK() as dev:`) or call `open()` / `close()`.
`close()` sends STOP if a capture is in progress.

| Method | Description |
|--------|-------------|
| `open()` | Find the device, detach any kernel driver, claim interface 0. Raises `ATKError` if not found. |
| `boot()` | Probe → identity → CFG → FPGA → parameters → START. Handles the "already armed" case. Sets `dev.identity`. Raises `ATKError` if the device does not answer. |
| `init(allow_atk=False)` | `boot()`. With `allow_atk=True`, fall back to launching ATK-Logic once if the device does not answer (not needed in practice). |
| `wake()` / `sleep()` | FPGA active / dormant (`0a 87 01` / `0a 87 00`). LED: red = not connected, green = connected, blue = capturing. `boot()` ends with the timed wake that keeps it green (0.9 s after `CMD_START`), `close()` calls `sleep()` |
| `pwm(channel, freq_hz, duty_percent=50)` / `pwm_stop(channel=None)` | Drive PWM output 0 / 1 (3.3 V, 1 Hz … 20 MHz, 5 ns resolution) / stop one or both. |
| `capture(timeout=None, rearm=None, cfg1=None, drain_ms=None, depth=None, sample_rate=None, threshold_v=None, trigger=None, trigger_position=0.01, trigger_timeout=30, buffer=None, channels=None) → Capture` | One complete capture with the given (or default) acquisition, then return the device to idle. `trigger={ch: 'R'\|'F'\|'C'\|'1'\|'0'}` waits for all conditions (0-based channels); `trigger_position` is the pre-trigger fraction (buffer mode is enabled automatically for it); `channels` selects which channels are recorded (the device sends only those; 1 GHz needs ≤ 8). Above rate × channels = 320 MS/s, or with a pre-trigger, the device buffers the capture (3.5 Gbit in total) and transfers it afterwards; limits: `protocol.max_depth()`; the timeout scales automatically. Raises `ATKError("incomplete capture …")` if fewer than 9 856 data frames arrived — the device is still re-armed and usable. |

Attributes: `identity` (dict: `mode`, `mcu_version`, `hw_version`, `level`, `fpga_version`, `model`; `protocol.describe_device()` formats it), `state`
(`"closed"`, `"open"`, `"idle"`, `"capturing"`).

### `class Capture`

| Member | Description |
|--------|-------------|
| `raw` | the raw stream bytes (~22 MB) |
| `t_start` | host wall-clock time (`time.time()`) when the trigger command was sent |
| `rate` | sample rate of this capture in Hz |
| `depth` | samples per channel requested |
| `packed` | list of 16 `uint8` arrays — 1-bit samples, LSB first, 1 250 000 bytes each (parsed lazily) |
| `nsamples` | samples per channel |
| `bits(ch) → ndarray` | unpacked samples (0/1, `uint8`) for one channel |
| `samples16() → ndarray` | `uint16` per sample, bit *n* = channel *n* (sigrok layout) |

### Functions

| Function | Description |
|----------|-------------|
| `split_channels(raw) → list[ndarray]` | Parse a raw stream into 16 packed bit arrays (see [protocol.md §7](protocol.md#7-stream-format)). |
| `frames_words(raw) → ndarray` | `(nframes, 2048)` de-interleaved frame bytes. |
| `data_frames(depth)` | Data frames the device sends for a depth (16 × ⌈depth/8 ÷ 2032⌉). |
| `run_atk_init(timeout=30)` | Optional fallback: start ATK-Logic, wait for `设备连接成功`, SIGKILL it. |

### `atk.protocol` — building commands

| Function | Description |
|----------|-------------|
| `fpga_command(type, payload=b"")` | Any 2048-byte FPGA command with a valid checksum |
| `parse_fpga_command(cmd)` | → `type`, `payload`, `crc_ok` |
| `capture_params_command(depth, trigger_fraction=0.01, sample_rate=20e6, threshold_v=1.6, buffer=False)` | Command `0x11` |
| `simple_trigger_command(conditions=None, enabled=None)` | Command `0x12` — trigger conditions and recorded channels |
| `pwm_command(channel, freq_hz, duty)` / `pwm_stop_command(channel)` | Command `0x17` |
| `gcrc32(data)` | The vendor checksum (zlib CRC-32, register starts at 0, inverted) |
| `to_device(buf)` / `from_device(raw)` | The 4-lane 16-bit word interleave |
| `SAMPLE_RATES`, `RATE_INDEX` | rate index ↔ Hz |
| `ATKError` | Raised for protocol-level failures. |

---

## `atk.analysis` reference

### Signals as edge lists

A channel is stored as a `Signal`: its initial level `l0`, a sorted `int32` array `e` of
sample indices where the level toggles (sample `e[i]` is the first one with the new level),
and the length `n`. This is lossless, tiny for real-world signals (the `hello world` channel
is 78 edges instead of 1.25 MB) and makes measurements and decoders fast.

```python
l0, edges = A.packed_edges(packed_bytes)     # LSB-first packed bits → edge list
sig = A.Signal(l0, edges, n)
sigs = A.signals_from_packed(cap.packed)     # all 16 channels
```

| `Signal` member | Description |
|-----------------|-------------|
| `nedges` | number of transitions |
| `level_at(t)` | level(s) at sample index / array of indices |
| `after_edge_levels()` | level right after each edge |
| `to_bits()` | back to a full 0/1 array |
| `high_fraction()` | fraction of time high |
| `wave(start, end, px)` | view summary: `{"l0", "e": [...]}` exact edges if ≤ 2·px, else `{"l0", "b": "0120…"}` one char per pixel (`2` = mixed) |
| `measure(t)` | around sample `t`: `level`, `prev`/`next` edge, `width`, `period`, `duty` |
| `stats(rate)` | edges, initial/final level, high fraction, first/last edge, min/max pulse, median high/low, period, frequency, duty, `periodic` |
| `edges_between(start, end, limit)` | edges in a window with the level after each, `truncated` flag |

### Decoders

All decoders return a list of **annotation** dicts:

```python
{"s": 4788442, "e": 4790178,      # start / end sample (start bit … end of stop bit)
 "row": "UART",                    # display row
 "val": 104, "text": "h",          # value and formatted text
 "kind": "data",                   # "data" | "ctrl" (start/stop) | "err"
 "err": "frame"}                   # only on errors: "parity", "frame", …
```

```python
A.decode_uart(sig, rate, baud=115200, data_bits=8, parity="none",   # "even" | "odd"
              stop_bits=1, invert=False, msb_first=False,
              fmt="ascii", row="UART")                                # fmt: ascii | hex | dec | bin

A.decode_spi(clk, mosi, miso, cs, cpol=0, cpha=0, bits=8, msb_first=True,
             cs_active_low=True, fmt="hex", row="SPI")                # mosi/miso/cs may be None

A.decode_i2c(scl, sda, fmt="hex", row="I2C")    # S / Sr / P, "W 50" address, data, NACK

A.decode_can(rx, rate, bitrate=500_000, sample_point=0.75,         # classic CAN 2.0A/B
             fmt="hex", row="CAN")                                 # on the CAN_RX logic line

A.decode_onewire(dq, rate, overdrive=False, threshold_us=15,       # 1-Wire, standard or
                 fmt="hex", row="1-Wire")                          # overdrive speed

A.decode_ws2812(din, rate, order="GRB", t0h_max_us=0.6,           # WS2812 / NeoPixel
                t1h_min_us=0.6, reset_us=20, row="WS2812")
```

* **CAN** — finds SOF (falling edge after ≥ 10.5 recessive bit times), hard-syncs on it and
  re-anchors the bit timing on every recessive→dominant edge (±1–2 % clock drift is fine), samples
  each bit at `sample_point`, removes stuff bits (6 equal bits → `stuff error`), parses standard
  and extended frames: `SOF`, `ID 123` / `ID 1ABCDEF0 ext` (+ ` RTR`, `val` = ID), `DLC n`, up
  to 8 data bytes (DLC > 8 → 8), `CRC xxxx` (CRC-15, `err="crc"` on mismatch), `ACK` / `NACK`,
  `EOF`; broken delimiters / EOF are `err="form"`. CAN FD is not supported. `can_crc15(bits)`
  is the checksum helper.
* **1-Wire** — low pulses ≥ 400 µs are `RESET`, a 40–300 µs pulse starting ≤ 80 µs later is
  `PRESENCE` (else `no presence`, err), shorter pulses (≤ 200 µs) are bit slots: low ≤
  `threshold_us` (the master's 15 µs sample point) → 1, longer → 0. Bytes are LSB first; the
  first byte after a reset is named if it is a ROM command (`SKIP ROM (CC)`, `MATCH ROM (55)`,
  `READ ROM (33)`, `SEARCH ROM (F0)`, `ALARM SEARCH (EC)`, …). After a search the 64
  bit/complement/direction triplets become one `ROM xxxxxxxxxxxxxxxx` annotation (family code
  in the low byte). `overdrive=True` divides all times by 8. A switch to overdrive in the middle
  of a capture is not followed.
* **WS2812** — each high pulse is a bit (≤ `t0h_max_us` → 0, ≥ `t1h_min_us` → 1; in between or
  > 3 µs marks the LED `err="timing"`), a low gap > `reset_us` ends a frame (`RESET`). 8 bits
  per letter of `order`, MSB first: one annotation per LED with text `#RRGGBB` (` W40` added for
  RGBW), `val` = 0xRRGGBB, `idx` = position in the frame and `color` (the web app fills the box
  with it). Leftover bits at the end of a frame are `N bits` (err).

`run_decoders(signals, rate, decoders)` runs a list of decoder configs (the format the web
app sends) and returns all annotations sorted by time. Rows are named after the decoder:
`"<name> RX"` / `"<name> TX"` for UART, `"<name> MOSI"` / `"<name> MISO"` for SPI, `"<name>"`
for I²C, CAN, 1-Wire and WS2812. Channels are 0-based here (`1` = CH02):

```python
A.run_decoders(sigs, 20e6, [
    {"type": "uart", "name": "GPS", "ch": {"rx": 1}, "baud": 9600},
    {"type": "spi",  "name": "FLASH", "ch": {"clk": 4, "mosi": 5, "miso": 6, "cs": 7}, "cpol": 0, "cpha": 0},
    {"type": "i2c",  "name": "IMU", "ch": {"scl": 8, "sda": 9}},
    {"type": "can",  "name": "CAN", "ch": {"rx": 10}, "bitrate": 500000, "sample_point": 0.75},
    {"type": "onewire", "name": "DS18B20", "ch": {"data": 11}, "overdrive": False},
    {"type": "ws2812", "name": "LEDS", "ch": {"data": 12}, "order": "GRB"},
])
```

`find_decoded(ann, match) → [sample, …]` searches decoded annotations — the software trigger
behind the web app's *decoded match*: `"0x50 10"` = these bytes one after another in one row
(values from the text, so I²C `W 50` counts as 0x50), anything else = text inside one annotation
or across a row of single characters (UART), case-insensitive.

Two more types: `"sigrok"` ([sigrok decoders](#sigrok-decoders-atksigrok)) and `"auto"`
([auto-detection](#protocol-auto-detection-atkautodetect)) —
`{"type": "auto", "name": "Auto", "channels": [2, 5]}` detects the protocol(s) on those
channels and decodes with what it finds, in rows `"Auto · <label>"` (`"Auto · UART 115200 8N1 RX"`).

[`tests/test_decoders.py`](../tests/test_decoders.py) (`python3 tests/test_decoders.py`, also
runs under pytest) checks the decoders on synthetic signals: CAN standard / extended / RTR frames
with stuffing, DLC > 8, an independently computed CRC, a corrupted CRC, a missing ACK, a stuff
error and ±1 % bit-rate drift; 1-Wire reset / presence, ROM commands, read and write slots, a
SEARCH ROM and overdrive; WS2812 frames in GRB and RGBW; UART 8E1, SPI mode 0, I²C; and UART
`hello world` on the reference recording.

### Exporters

`captures` is a list of objects with `.t` (wall-clock start) and `.signals` (16 `Signal`s);
`names` is the list of 16 channel names.

| Function | Output |
|----------|--------|
| `export_sr(captures, names, rate) → bytes` | sigrok session (zip): opens in **PulseView** with sample rate and channel names. Several captures are concatenated (gaps dropped). |
| `export_vcd(captures, names, rate) → bytes` | Value Change Dump, 10 ns timescale. Captures are placed at their real wall-clock offsets, so **gaps are preserved**. |
| `export_bin(captures, rate=None) → bytearray` | raw samples: one little-endian `uint16` per sample, bit *n* = channel *n* (as `Capture.samples16()` / sigrok), no header; captures concatenated (gaps dropped), each contributing `min(Signal.n)` samples. Built in chunks from the edge lists, so the only full-size buffer is the result (2 bytes/sample). `rate` checks that all captures use it. Read back with `np.fromfile(path, "<u2")`; channel *c* = `(s >> c) & 1` |
| `export_csv(rows) → bytes` | decoded data, rows of `(capture, wall_time, sample, time_s, decoder, text, value, kind)` |

---

## File formats

### Recordings (`data/recordings/<YYYYmmdd-HHMMSS>/`)

Written by the web app's **Rec** button and by `atk/record.py`, read by the web app's
**Recordings** dialog.

* `session.json` — `{"started": <epoch>, "rate": 20000000, "depth": 10000000, "names": [...]}`
* `cap_NNNNNN.npz` — one per capture (`numpy.savez_compressed`):

| Array | Shape | Meaning |
|-------|-------|---------|
| `l0` | (16,) uint8 | initial level per channel |
| `n` | (16,) int64 | samples per channel |
| `t` | (1,) float | wall-clock start time |
| `e0` … `e15` | (k,) int32 | edge indices per channel |

A typical 500 ms capture is ~3.6 KB on disk (vs 20 MB raw).

```python
from atk.recordings import load_capture_file
t, sigs = load_capture_file("data/recordings/20261126-233904/cap_000001.npz")
```

### Raw stream dumps (`*.bin`)

`legacy/stream.py --out file.bin` writes the raw stream; `atk.driver.split_channels()` or
`legacy/decode.py` parse it.

---

## `atk.record` — headless recorder

Records back-to-back captures (or one every `--interval` seconds) without a browser, saves
them as a recording, and can print decoded UART text live.

```bash
python3 -m atk.record                                  # record until Ctrl+C
python3 -m atk.record --captures 100                   # stop after 100 captures
python3 -m atk.record --minutes 10 --uart 2:115200     # print CH02 UART while recording
python3 -m atk.record --interval 60 --minutes 1440     # one capture per minute for a day
python3 -m atk.record --activity-only --no-save --uart 2:115200   # live serial monitor
```

| Option | Meaning |
|--------|---------|
| `--captures N` | stop after N captures |
| `--minutes M` | stop after M minutes |
| `--interval S` | start a capture every S seconds, counted from the start of the previous one (0 = back-to-back; a capture that takes longer is followed immediately) |
| `--uart CH:BAUD` | decode UART on channel CH (1–16) and print lines (repeatable) |
| `--activity-only` | discard captures without any edges |
| `--no-save` | don't write to `data/recordings/` |
| `--rearm fast\|full` | re-arm mode |

Example output with the D1 mini test signal:

```
recording to data/recordings/20261126-233904
analyzer ready — Ctrl+C to stop
23:39:07.951  hello world
23:39:08.451  hello world
23:39:08.951  hello world
23:39:09.952  hello world
…
8 captures in 5.5s (72% coverage), 8 saved, 0 skipped
```

(The missing 23:39:09.451 line fell into a gap between captures.)

---

## Other scripts

| Script | Purpose |
|--------|---------|
| `legacy/boot.py` | first working boot sequence — `cd legacy && python3 boot.py --no-wait` |
| `legacy/stream.py` | one-shot capture to a raw `.bin` (`--seconds`, `--urbs`, `--out`) |
| `legacy/decode.py` | raw `.bin` → per-channel stats, UART decode, `--vcd`, `--sr` |
| `legacy/capture.py` | first end-to-end attempt (pyusb, synchronous) |
| `legacy/usb_connect.py`, `start_seq.py`, `get_chunk.py`, `test_endpoints.py`, `diag.py` | connection tests, command replay, libusb diagnostics |
| `tools/pcap_to_json.py`, `pcap_fields.py`, `pcap_dump.py` | export Wireshark captures to JSON / TSV / hex |
| `docs/tools/make_diagrams.py` | regenerate the SVG diagrams in `docs/images/` |
| `docs/tools/screenshots.py` | regenerate the web-app screenshots (headless Chrome) |
| `docs/tools/xwd2png.py` | convert an `xwd` window dump to PNG |

## Long captures with RLE

```python
cap = atk.capture(depth=400_000_000, rle=True)     # 20 s at 20 MS/s
sigs = analysis.signals_from_capture(cap)          # edge lists, without expanding the data
cap.nsamples, cap.truncated                        # truncated: device memory filled up
```

The device compresses in hardware, so quiet signals allow far more than its memory
(library limit 2 000 M). Avoid `cap.packed` / `cap.bits()` here, they expand everything in memory.

`atk.cancel.set()` from another thread aborts a running capture (`ATKError("capture cancelled")`).

`analysis.find_uart(sig, rate, b"hello", baud=115200)` returns the start sample of every occurrence
of the bytes in an 8N1 UART channel (software serial trigger).

## Glitch filter and waveform search

```python
clean = sig.filtered(5)                                  # without pulses of ≤ 5 samples
hits  = analysis.find_waveform(sigs, {1: "F", 2: "1"})   # CH02 falls while CH03 is high
```

Conditions are those of the hardware trigger. Two edge conditions must fall on the same sample;
with levels only, the hits are where the combination begins.

## Long stream captures

```python
from atk import protocol as P
cap  = atk.capture(depth=P.max_depth(20_000_000, 16))    # 1 G samples × 16 channels, 50 s
sigs = analysis.signals_from_capture(cap)                # block by block: ≈ 2× the raw data (2 GB) in RAM
```

## ATK-Logic session files (`atk.atkdl`)

```python
from atk import atkdl, analysis
f = atkdl.read_atkdl("data/vendor_samples/uart_tx_115200.atkdl")   # path, bytes or file object
f.rate, f.signals, f.enabled, f.trigger_sample                      # 16 Signals
analysis.run_decoders(f.signals, f.rate, f.our_decoders())          # decoders stored in the file
atkdl.write_atkdl("out.atkdl", signals, rate, enabled=[0, 1], trigger_sample=None)
```

Format: [protocol.md §9](protocol.md#9-atkdl-session-files). Files from `write_atkdl` open in
ATK-Logic itself (checked 2026-12-03, [screenshot](images/atkdl_in_atk_logic.png)).

## sigrok decoders (`atk.sigrok`)

The protocol library: runs libsigrokdecode protocol decoders on our captures. Folders searched,
first match wins: `$SIGROKDECODE_DIR`, your own (`decoders/` in the repo or `$ATK_DECODERS`, see
[custom-decoders.md](custom-decoders.md)), an installed libsigrokdecode (e.g. from PulseView:
`/usr/share/libsigrokdecode/decoders`) and ATK-Logic's folder (`/opt/apps/atk-logic/decoders`:
MIPI DSI, SDIO, QSPI, … — with it, every protocol of ATK-Logic's base and upper-layer lists is
there, 211 decoders in all). Where a stack needs an output only ATK-Logic's copy of a decoder
has (`ps2` → `ps2_keyboard`, `can`, `dmx512`), that copy is used. libsigrokdecode
embeds its own Python, so `atk.sigrok` is a small pure-Python stand-in for its `sigrokdecode`
module (API 3: `wait()` conditions, `put()`, `register()`, `samplenum`, `matched`) fed from the
edge lists. The decoders themselves are not shipped here.

```python
from atk import sigrok
sigrok.list_decoders()       # 211 here: id, name, kind base/upper, chain, origin, channels, options
sigrok.decode(sigs, rate, "am230x", {"sda": 0}, {"device": "dht11"})
sigrok.decode(sigs, rate, ["uart", "modbus"], {"rx": 1, "tx": 0}, {"baudrate": 9600})
sigrok.decode(sigs, rate, ["eeprom24xx"], {"scl": 7, "sda": 6})    # lower layers added: i2c
sigrok.chain_for("ds18b20")   # ['onewire_link', 'onewire_network', 'ds18b20']
sigrok.reload()               # after adding or editing a decoder in decoders/
analysis.run_decoders(sigs, rate, [{"type": "sigrok", "name": "EEPROM", "ids": ["i2c", "eeprom24xx"],
                                    "ch": {"scl": 7, "sda": 6}, "options": {}}])
```

A decoder that raises keeps the annotations it made so far plus an error annotation
(`decoder stopped: …`), as libsigrokdecode does; decoders' `print()` output is dropped.
`ir_irmp` needs the native IRMP library: `tools/irmp/build_irmp.sh` builds `lib/libirmp.so` from the libsigrokdecode sources (no glib needed), loaded automatically (`$ATK_LIBIRMP` for another path); the `needs` field says so while it is missing.

Speed: about 650 k edges/s, so `start`/`end` (samples) limit long, busy captures. In
`run_decoders`, more than 3 M edges are refused unless a window is given. Decoders that step
sample by sample (`wait()` without conditions, e.g. WS281x) are slower still. Bit-level rows are
hidden unless `bits=True`. Verified on the vendor captures: UART and CAN match our decoders;
Modbus (38 CRCs correct), 24xx EEPROM, SPI flash, DHT11, USB PD and SWD decode
(`tests/test_sigrok.py`); the library itself in `tests/test_protocol_library.py`. All 211
decoders load and run (ir_irmp with the built IRMP library); on random signals 206 run without error (the rest stop on their own bugs with
nonsense input).

## Protocol auto-detection (`atk.autodetect`)

Finds out which protocol is on which channel and with which settings, from the timing of the
edges, and checks each guess by decoding part of the capture with our own decoders (error-free
frames = confidence; protocol tables, candidate format, results and limits in
[autodetect.md](autodetect.md)). Single pins (`atk/autodetect.py`): UART (baud, data bits, parity, stop
bits, polarity), LIN, DMX512, MIDI, CAN (bit rate), 1-Wire, WS2812, IR NEC / RC5 / SIRC,
AM230x / DHT11, USB PD, generic Manchester, PWM / clock. Several channels
(`atk/autodetect_bus.py`): I²C, SPI (CPOL/CPHA, word size, CS), dual/quad SPI, I²S / TDM, SWD,
JTAG, MDIO, PS/2, Wiegand, UART pairs, with the role of each channel. Channels are 0-based.

```python
from atk import analysis as A, atkdl, autodetect

f = atkdl.read_atkdl("data/vendor_samples/uart_tx_115200.atkdl")
r = autodetect.detect(f.signals, f.rate)               # all channels; channels=[…], start=, end= to narrow
for c in r["best"]:
    print(c["label"], c["channels"], f'{c["confidence"]:.0%}', c["evidence"])
# UART 115200 8N1 {'rx': 0} 98% 56 frames, 0 framing/parity errors; bit 8.68 µs (measured 115200 baud)

ann = A.run_decoders(f.signals, f.rate, [c["decoder"] for c in r["best"] if c["decoder"]])
```

`detect(signals, rate, channels=None, start=0, end=None, buses=True, min_confidence=0.5)` returns

| key | |
|-----|--|
| `channels` | `{ch: [candidate, …]}` — every analysed channel, ranked (may be empty) |
| `buses` | bus candidates (only with `buses=True` and more than one channel) |
| `best` | non-overlapping choice: buses with confidence ≥ 0.7 claim their channels, then the best single-pin result for each remaining channel |
| `idle` | channels without (enough) activity |
| `ms` | time taken |

A **candidate**:

```python
{"protocol": "uart", "label": "UART 115200 8N1", "confidence": 0.98,
 "channels": {"rx": 0},                                # role → channel
 "params": {"baud": 115200, "data_bits": 8, "parity": "none", "stop_bits": 1, "invert": False},
 "decoder": {"type": "uart", "name": "UART", "ch": {"rx": 0}, "baud": 115200, ...},   # or None
 "evidence": "56 frames, 0 framing/parity errors; bit 8.68 µs (measured 115200 baud)",
 "preview": "ALIENTEKALIENTEK…"}
```

`decoder` is a config `run_decoders()` accepts as is — an own decoder where there is one,
otherwise a `"sigrok"` config (LIN, DMX512, MIDI, IR, DHT11, USB PD, PWM, I²S, SWD, JTAG, MDIO, PS/2,
Wiegand). Confidence ≥ 0.9: decoded cleanly with many frames; 0.7–0.9: a few errors or few
frames; 0.5–0.7: the timing fits but there was little to verify. Noise, single edges and plain
clocks are never reported as a protocol (a clock is `clock` / `pwm`); `decoder` is `None` where there
is nothing to decode with (generic Manchester).
`detect_channel(sig, rate, ch)` ranks the candidates of one pin; `profile(sig, rate)` returns
the timing features it works from (edges, idle level, pulse widths, periodicity, bursts).
Detection looks at no more than ~200 k edges per channel and never runs the slow sigrok route.

The web app's **Detect protocols…** dialog and Auto-detect decoder
([web-app.md](web-app.md#protocol-auto-detection)) and the MCP tool `detect_protocols`
([mcp-server.md](mcp-server.md)) are built on this.

## Per-sample CSV and channel copy

```python
analysis.export_samples_csv([cap], names, rate)    # ATK-Logic's CSV layout, one row per change
analysis.copy_channel(sig, n, src_shift=0)         # a Signal re-cut to n samples, shifted
```

## Gap-free streaming (roll mode)

```python
for start, sigs in atk.roll(sample_rate=20_000_000, channels=None, chunk_s=0.5):
    ...            # 16 Signals for samples start … start + 0.5 s; leave the loop to stop
```

One continuous stream (collect type 3) cut into chunks; edges across chunk borders are kept.
Needs rate × channels ≤ 320 MS/s. `wake()` / `sleep()`: asleep, the analyzer does not capture.
