# ATK Logic — web app

A browser-based logic-analyzer front end for the ATK DL16 Plus, built on the
[Python driver](python-library.md). Single and continuous capture, a waveform viewer with
measurements, UART/SPI/I²C/CAN/1-Wire/WS2812 decoders, protocol auto-detection, a live serial console,
recording to disk and export to PulseView.

![Web app — overview with live console](images/webapp_overview.png)

---

## Contents

* [Running it](#running-it)
* [Tour](#tour)
* [Waveform viewer](#waveform-viewer)
* [Hardware trigger](#hardware-trigger)
* [PWM outputs](#pwm-outputs)
* [Decoders](#decoders)
* [Protocol auto-detection](#protocol-auto-detection)
* [Live console](#live-console)
* [Continuous capture, triggers and recording](#continuous-capture-triggers-and-recording)
* [Export](#export)
* [Themes and settings](#themes-and-settings)
* [Keyboard and mouse](#keyboard-and-mouse)
* [HTTP / WebSocket API](#http--websocket-api)
* [Architecture](#architecture)
* [Troubleshooting](#troubleshooting)

---

## Running it

```bash
cd alientek
source myenv/bin/activate          # first time: pip install -r requirements.txt
python3 -m webapp --open       # → http://127.0.0.1:8080
```

| Option | Default | Meaning |
|--------|---------|---------|
| `--port` | `8080` | HTTP port |
| `--host` | `127.0.0.1` | bind address (localhost only by default — the API controls hardware) |
| `--no-connect` | off | don't connect to the analyzer on start-up (e.g. to browse recordings) |
| `--open` | off | open the UI in the default browser |
| `--device` | first found | USB location of the analyzer (e.g. `3-9`) when several are plugged in; also `$ATK_DEVICE` |
| `--list-devices` | | list connected analyzers with their USB location and exit |

On start-up the server connects to the analyzer and boots it — no vendor software is
involved. The status pill turns green (**ready · DL16 Plus**; firmware versions and USB location in its
tooltip) when the device is booted. The small chip at its right end shows the colour the analyzer's
own LED should have: red = not connected, green = connected, blue = capturing.

**Several analyzers:** run one backend per analyzer, each on its own port:
`python3 -m webapp --port 8080 --device 3-9` and `python3 -m webapp --port 8081 --device 3-10`.
The USB location stays the same as long as each analyzer stays in the same USB socket.

The front end is plain HTML/CSS/JavaScript with no build step and no internet access needed.
Stop the server with Ctrl+C (or `pkill -f 'python3 -m webapp'` if it runs in the background).

---

## Tour

| Area | What's there |
|------|--------------|
| **Top bar** | device status, **Connect**, **Capture** (single), **Run/Stop** (continuous), **Rec** (record to disk), the current acquisition (sample rate · samples · length — click to change), live statistics (captures, cycle time, coverage), **Export**, **Recordings**, settings, theme toggle |
| **Channels** | show/hide, colour picker, rename, and per-capture activity (edge count, or `hi`/`lo` for flat lines). `all` / `active` buttons |
| **Decoders** | UART / SPI / I²C / CAN / 1-Wire / WS2812 / protocol library (200+) / Auto-detect decoders; click one to edit, checkbox to enable; **detect…** finds the protocols on the capture |
| **Captures** | history of captures with time, gap since the previous capture, a 16-cell activity strip and a decoded-text preview. **follow** keeps the newest capture on screen |
| **Viewer** | time ruler, channel rows, decoder rows under their channel, overview strip below |
| **Bottom panel** | **Console** (live decoded text), **Annotations** (table of every decoded item), **Log** (server events) |
| **Status bar** | cursor time, cursors A/B, Δt, 1/Δt, zoom level |

---

## Waveform viewer

![Zoomed in on the UART message](images/webapp_uart_zoom.png)

* **Zoom** with the mouse wheel (around the mouse pointer), `+` / `-`, or double-click.
  **fit** shows the whole 500 ms; **activity** zooms to the region with edges.
* **Pan** by dragging, with Shift + wheel, a horizontal trackpad swipe, or the ← / → keys.
* **Overview strip** under the viewer shows the activity of every channel over the whole
  capture; click or drag in it to jump.
* Detail is exact at any zoom level: the server sends exact edges when few are visible
  and per-pixel summaries otherwise (mixed regions are drawn as solid blocks).
* The view (capture and range) is kept in the URL — reload, or share
  `http://127.0.0.1:8080/#cap=8&s=2690000&e=2715000`.

### Measurements

![Hover measurement and A/B cursors](images/webapp_measure.png)

* **Hover** over a channel to see its level, the width of the pulse under the pointer, the
  period, frequency and duty cycle. The gutter shows each channel's level (`0`/`1`) at the
  pointer.
* **Click** to place cursor **A**, **Shift+click** or **right-click** for cursor **B**.
  Cursors snap to a nearby edge. The status bar shows Δt, 1/Δt and the sample count between
  them. **Esc** clears them.

---

## Hardware trigger

![Trigger on CH02's falling edge](images/webapp_trigger.png)

Each row of the channel list has a trigger selector: `–` none, `↑` rising edge, `↓` falling
edge, `↕` any edge, `1` high, `0` low. With any condition set, every capture waits for **all**
conditions to hold at once and records the configured **trigger position** (default 10 %)
before the trigger point; the top bar shows a `⚡` badge with the active trigger. A capture
that sees no trigger within the **wait** time (default 10 s) is skipped with a log message.
In continuous mode this gives triggered, back-to-back captures. **clear triggers** in
settings removes them.

## PWM outputs

The settings dialog has controls for the analyzer's two PWM outputs (header pins PWM0 /
PWM1, 3.3 V): frequency 1 Hz – 20 MHz, duty 0–100 %, start / stop. Wire a PWM pin to a
channel input to use it as a test signal — below, PWM0 at 1 kHz / 25 % looped back to CH03 and
measured by hovering:

![PWM0 looped back to CH03](images/webapp_pwm.png)

### Long captures (RLE)

![20 s RLE capture at 20 MS/s](images/webapp_rle.png)

20 s at 20 MS/s (400 M samples per channel). `.sr` and `.bin` export are refused above 400 M
samples in total because they store every sample; use VCD.

## Decoders

![Decoder editor](images/webapp_decoder_dialog.png)

Decoded data is drawn as labelled boxes in a row directly under the decoded channel
(errors in red, start/stop conditions in amber). Hover a box for its value in hex, decimal
and binary.

| Protocol | Channels | Options |
|----------|----------|---------|
| **UART** | RX, TX (either optional) | baud, 5–9 data bits, parity none/even/odd, 1/1.5/2 stop bits, inverted (idle-low), MSB first, display ascii/hex/dec/bin |
| **SPI** | CLK, MOSI, MISO, CS (CS optional) | CPOL, CPHA, word size, bit order, CS active level, display format |
| **I²C** | SCL, SDA | display format. Shows `S`/`Sr`/`P`, `W 50` / `R 50` addresses, data, NACK |
| **CAN** | CAN RX (logic level from the transceiver's RXD, recessive = high) | bit rate (default 500 000), sample point (0–1, default 0.75), display format. Classic CAN 2.0A/B: `SOF`, `ID 123` / `ID 1ABCDEF0 ext` (+ `RTR`), `DLC`, data bytes, `CRC` (checked), `ACK` / `NACK`, `EOF`; stuff, CRC and form errors in red |
| **1-Wire** | Data (DQ) | overdrive, 0/1 threshold (µs, default 15), display format. `RESET`, `PRESENCE` / `no presence`, the ROM command after a reset (`SKIP ROM (CC)` …), bytes LSB first, the ROM found by a `SEARCH ROM` |
| **WS2812** | Data (DIN) | colour order (default GRB; RGBW etc. for 4-channel LEDs), 0/1 high-time limits, reset time. One box per LED, `#RRGGBB` and filled in the LED's colour, `RESET` between frames |

![Adding an I²C decoder](images/webapp_add_decoder.png)

Decoders run on the server and results are cached per capture. Decoder settings, channel
names and colours are stored in the browser (localStorage).

### Protocol library (200+ protocols)

![Protocol library: search, base / upper layer / custom, the stack of layers](images/webapp_library.png)

**Decoders → + add → Protocol library** offers every protocol decoder found on the system — all
of ATK-Logic's **Base Protocol** (90) and **Upper Layer Protocol** (90) lists, the libsigrokdecode
set (e.g. from PulseView) and your own decoders, 211 here:

- **Search** by name, chip or bus (`eeprom`, `ds18b20`, `can`) and filter **Base** (decoders that
  read channels), **Upper layer** (decoders that stack on another one) or **Custom**.
- Picking an upper-layer protocol builds its **stack** by itself: 24xx EEPROM → `I²C → 24xx EEPROM`,
  DS18B20 → `1-Wire link → 1-Wire network → DS18B20`, UDP → `NRZ-I → 4B5B → Ethernet → IPv4 → UDP`.
  Every lower layer can be swapped (e.g. a different I²C decoder), **+ layer** decodes further on
  top, **✕** removes the top layer.
- The channels of the bottom decoder and the options of every layer (with their descriptions)
  follow; bit-level rows are hidden unless ticked.

![The 24xx EEPROM decoder on top of I²C](images/webapp_sigrok.png)

The library decoders are written in Python (about 650 k edges/s) and run in a separate worker
process, so the viewer stays responsive while they work ("decoding…" next to the capture title).
On a busy capture (more than 300 k edges on their channels) they decode the part around the view
first — 3 view widths, or the middle ~1.2 M edges' worth when zoomed far out — and the note says
so ("library decoders: 30 ms around the view"); pan or zoom out of that range and the new range is
decoded after a short pause. Our own decoders always decode the whole capture. Opening a vendor `.atkdl` file uses these decoders when its
stored decoders have no built-in equivalent.

**Custom protocols:** put a decoder in the repo's `decoders/` folder (two examples are there) and
click **Reload** at the bottom of the dialog — see [custom-decoders.md](custom-decoders.md).
`ir_irmp` needs the native IRMP library, which ATK-Logic doesn't install: `tools/irmp/build_irmp.sh` builds it into `lib/libirmp.so` (no root, no glib) and the library picks it up.

### Waveform search

![Waveform search](images/webapp_find.png)

Set the search box to **waveform** and type conditions such as `CH02=F CH03=1` (R rising, F
falling, C any edge, 1 high, 0 low; channel names work too). All must hold at once; ‹ › step
through the matches. With both cursors set, only the range between them is searched.

### Search and annotation table

![Searching decoded data](images/webapp_search.png)

Type in **Search decoded data…** (or press `/`) to find text across decoded rows — matches
can span several bytes (`world` above). Enter / Shift+Enter or the ‹ › buttons step through
matches. The **Annotations** tab lists every decoded item with time and value; filter it
and click a row to jump there.

![Annotations table](images/webapp_annotations.png)

---

## Protocol auto-detection

![Detect protocols dialog](images/webapp_autodetect.png)

Don't know what is on a pin, or at which baud rate? **Decoders → detect…** (or right-click a
channel name in the viewer or the channel list → **Detect protocol on CH0x…**) looks at the
selected channels of the shown capture and reports what it finds, with the settings:

* **one pin** — UART (baud, data bits, parity, stop bits, polarity), LIN, DMX512, MIDI, CAN
  (bit rate), 1-Wire, WS2812, IR NEC / RC5 / SIRC, DHT11 / AM230x, USB PD, PWM / clock;
* **several pins** (with *Look for buses* ticked) — I²C, SPI (with CPOL/CPHA, word size, CS),
  I²S, SWD, JTAG, MDIO, PS/2, Wiegand, UART pairs — and which line has which role.

Each result is checked by decoding part of the capture; the confidence bar says how well
that went (green ≥ 90 %: many frames without errors; blue 70–90 %; amber: the timing fits
but there was little to verify). The table shows the channels with their roles in the
channel colours, the evidence (frames, errors, bit time …) and a preview of the decoded data.
**Add decoder** puts a result into the decoder list (an equal decoder already there is just
enabled), **Add all best** adds every result. Other candidates per channel and bus
candidates that lost are listed under **Alternatives**; channels without activity under
*Idle*. The defaults are the visible channels that have edges; **active** / **visible** /
**none** change the selection. Results are cached per capture.

Protocols without a built-in decoder are added as sigrok decoders (needs libsigrokdecode).
PWM / clock results decode as frequency and duty cycle (sigrok `pwm`); results without any decoder
(e.g. generic Manchester) are listed as *label only*.

### Auto-detect decoder

![Auto-detect decoder](images/webapp_autodetect_decoder.png)

**+ add → Auto-detect** (or right-click a channel → **Add Auto-detect decoder on CH0x**) is a
decoder that detects again on every capture — useful when the signal on a pin changes, or for
a quick look while probing. Pick one pin (pin mode) or several (bus mode too). Its rows are
named `<name> · <what was found>` (e.g. `Auto · UART 115200 8N1 RX`) and drawn under the
channel the result belongs to; with nothing found there is one `no protocol found on CH0x`
row. While editing, the dialog shows what it currently finds on the shown capture;
**Make fixed decoder(s)** replaces the Auto-detect decoder with those decoders and their
fixed settings (faster, and the settings no longer change between captures).

---

## Live console

The **Console** tab works like a serial monitor fed by the analyzer: every new capture is
decoded with the active decoders and appended.

* **timestamps** — wall-clock time of the start of each line
* **capture separators** — a divider with capture number and gap
* **text / hex** display
* lines cut by a gap between captures are marked `⋯`
* **from memory** — decode every capture currently in memory into the console (useful after
  loading a recording)
* the console text can be saved from **Export → Console text**

With the D1 mini test signal the console shows a line every 500 ms; about one line in four
is missing because it fell into a gap between captures (see below).

---

## Continuous capture, triggers and recording

**Run** captures back to back until **Stop**. Each cycle takes about 0.65–0.69 s for 500 ms
of signal, so ~72–77 % of the time is recorded, with gaps of ~150–200 ms. The gap before each
capture is shown in the capture list. Gap-free recording isn't possible: the stream already
runs at ~40 MB/s, the practical limit of USB 2.0.

With **Capture every N s** set, **Run** instead starts one capture every N seconds (like the
vendor app's cyclic sampling with a "sampling interval"): the interval counts from the *start*
of the previous capture, and a capture that takes longer than the interval is followed
immediately. Between captures the stats line counts down to the next one (`next in 12.3 s`);
**Stop** (or Cancel) ends the run at once, and a changed interval applies to the wait in
progress. Coverage is then capture length / interval.

**Toolbar:** the sample rate and the capture length are dropdowns next to the run buttons. Lengths
that are too long for the current rate, recorded channels and mode are greyed out (e.g. 60 s at
20 MS/s × 16 channels, where the limit is 50 s); "custom…" takes any length in ms. Rates above the
USB streaming limit are marked "buffered". 1 GS/s takes at most 8 channels: hide channels in the
channel list until ≤ 8 are shown and it becomes selectable ("records the 6 shown"); picking it
records only the shown channels (the toolbar shows "6 ch"), and showing / hiding channels then
changes what is recorded. Changing the rate shortens the length if it would no longer fit.

The **settings** (gear icon) are grouped in tabs: *Capture* (rate, length, threshold presets per
logic family — 1.2 / 1.8 / 2.5 / 3.3 V logic, 5 V TTL / CMOS — or custom, glitch filter, recorded
channels, RLE), *Trigger*, *Continuous run* (back to back, gap-free stream or one capture every N s;
keep filters; stop conditions), *PWM outputs* and *Appearance*. A summary line shows samples, raw
data size, whether the capture streams or is buffered, and the longest possible length.

![Settings: continuous run](images/webapp_settings_run.png)

![Gap-free run: 0.5 s captures with 0 ms gaps, coverage 100 %](images/webapp_gapless.png)

Settings (gear icon) for unattended runs:

| Setting | Effect |
|---------|--------|
| **Keep captures: only with activity** | software trigger — captures with no edges (on the *trigger channels*, or any channel) are discarded |
| **Trigger channels** | e.g. `1,2`; empty = any channel |
| **Keep captures: only with UART data** + **UART match** | software serial trigger — keep only captures whose 8N1 UART (channel, baud) contains the text, or hex bytes starting with `0x`. Combine it with a hardware falling-edge trigger on that channel. Can miss data between captures |
| **Keep captures: only with a decoded match** + **Decoded match** | software trigger on **any** decoder from the Decoders panel (I²C, SPI, CAN, library protocols …): keep only captures whose decoded data contains the text (inside one annotation or across UART characters, case-insensitive) or the bytes `0x50 10` one after another in one row (I²C: address 0x50, then 0x10). With *Stop the run at the first capture that is kept* it stops at the first match |
| **Detect the protocols on the first capture of a run** | Run starts as usual; the first capture goes through protocol auto-detection and the decoders it finds are added (like Detect protocols → Add all best) |
| **Gap-free continuous run (roll mode)** | Run streams continuously and cuts the stream into 0.5 s captures with no sample lost (coverage 100 %); needs rate × channels ≤ 320 MS/s, ignores trigger / interval / RLE. A settings change restarts the stream (one short gap) |
| **Stop continuous run on activity / UART match** | stop as soon as a capture with activity arrives |
| **Stop after N captures** | stop automatically |
| **Capture every N s** | continuous runs: start a capture every N seconds (0 / empty = back-to-back, max 86400) |
| **Captures kept in memory** | ring-buffer size (default 200). Captures are stored as edge lists, so even thousands of typical captures fit in memory |
| **Sample rate** | 1 MS/s – 1 GS/s (500 MS/s on all 16 channels, 1 GS/s on ≤ 8: with at most 8 channels shown in the channel list, 1 GS/s can be picked and then records only those — the toolbar and this list say so). Above rate × channels = 320 MS/s captures are buffered on the device and take longer |
| **Record only visible channels** | the analyzer sends only these channels — less data, faster captures, required for 1 GS/s. While it is on, showing / hiding a channel changes what is recorded |
| **Trigger position / wait** | percentage recorded before the trigger; how long each capture waits for it |
| **Capture length** | milliseconds per capture (depth = rate × length, 16 channels: 1 G samples while streaming, e.g. 547 M at 25 MS/s and 226 M at 500 MS/s when buffered, 218 M with a pre-trigger, 2 G with RLE; the limit is checked when you change it) |
| **Glitch filter** | `channel:ns` list, e.g. `2:100, 3:50` — hides pulses up to that width everywhere (view, measurements, decoders, exports), also in captures already in memory; recordings keep the original data |
| **RLE compression** | hardware compression for long captures of quiet signals; the capture ends early (marked *truncated*) if the device memory fills up. A long capture can be stopped with **Cancel** (the Capture button) |
| **Input threshold** | −5 … +5 V (1.6 V suits 3.3 V logic) |
| **Re-arm mode** | `fast` (STOP only, default) or `full` (the vendor's re-arm sequence, ~3.5 s/capture) |

**Rec** saves every capture to `data/recordings/<date-time>/` (about 3.6 KB per capture for a
simple signal). **Recordings** lists saved sessions; **Load** brings one back into the viewer
with its original timing and gaps.

![Recordings dialog](images/webapp_recordings.png)

For long unattended recordings without a browser use [`atk/record.py`](python-library.md#atkrecord--headless-recorder).

---

## Export

**Export → ATK-Logic session (.atkdl)** writes the current capture in the vendor's format —
ATK-Logic opens it with the channel names and waveforms:

![Our .atkdl export opened in ATK-Logic](images/atkdl_in_atk_logic.png)

**Export → Samples (.csv)** writes one row per change of any channel in ATK-Logic's CSV layout
(`; Sample rate:` … header, `SystemTime, Time(s), CH…`). The **Recordings** dialog can also copy a
channel from another capture with the same sample rate into the shown one, aligned at the start or
at the triggers of imported files (the vendor's *import project channel to channel*).
**Recordings → Open .atkdl file…** opens a vendor session as a new capture, adds its decoders
(UART, I²C, SPI, CAN, WS2812) and puts cursor A on its trigger. The vendor's examples are in
`data/vendor_samples/`.

![Export menu](images/webapp_export_menu.png)

| Export | Notes |
|--------|-------|
| **.sr** (current capture) | sigrok session — open in **PulseView** with sample rate and channel names |
| **.vcd** (current capture) | Value Change Dump for GTKWave, PulseView, etc. |
| **.csv** | decoded data: capture, wall time, sample, time, decoder, text, value, kind |
| **.vcd — all captures** | real timing: captures placed at their wall-clock offsets, gaps preserved |
| **.sr — all captures** | concatenated (gaps removed) |
| **Raw binary (.bin)** — current / all captures | every sample as a little-endian `uint16`, bit *n* = CH *n+1* (the sigrok logic layout); no header, captures concatenated (gaps removed). The sample rate is in the file name: `atk_<date>-<time>_<N>cap_20MHz_u16le.bin`. Read it with `numpy.fromfile(path, "<u2")` |
| **Console text** | the console as `.txt` |

![An exported capture in PulseView](images/pulseview_sr.png)

---

## Themes and settings

![Light theme](images/webapp_light.png)

* **Theme:** dark, light or follow the system (`T` toggles light/dark).
* **Accent colour:** eight presets.
* **Row height:** compact / normal / large; optional high-level shading and grid lines.
* Sidebar width and bottom-panel height are draggable.
* All UI preferences persist in the browser; acquisition settings live on the server.

![Settings dialog](images/webapp_settings.png)

---

## Keyboard and mouse

| Key | Action |
|-----|--------|
| `Space` | single capture |
| `R` | run / stop continuous capture |
| `F` | fit whole capture |
| `A` | zoom to activity |
| `+` / `-` | zoom in / out |
| `←` / `→` | pan |
| `[` / `]` | previous / next capture |
| `/` | focus search |
| `Esc` | clear cursors |
| `T` | toggle light / dark |

| Mouse | Action |
|-------|--------|
| wheel | zoom around pointer |
| Shift + wheel, horizontal swipe | pan |
| drag | pan |
| double-click | zoom in 4× |
| click | cursor A (snaps to edges) |
| Shift + click, right-click | cursor B |
| right-click a channel name (viewer or channel list) | menu: detect protocol, add an Auto-detect decoder, hide |
| click / drag in overview | jump |

---

## HTTP / WebSocket API

Everything the UI does goes through this API, so it can be scripted (`curl`, Python).
All bodies are JSON.

### Device control

| Method & path | Body | Effect |
|---------------|------|--------|
| `GET /api/status` | | state, `led` (the analyzer's LED: `red` = not connected, `green` = connected, `blue` = capturing; the chip in the status pill), identity, settings, statistics; `next_capture_in` = seconds until the next capture while a continuous run pauses for `interval_s` (else `null`) |
| `POST /api/connect` | `{"allow_atk": true}` | (re)connect and boot |
| `POST /api/disconnect` | | release the device |
| `POST /api/capture` | | one capture |
| `POST /api/start` / `POST /api/stop` | | continuous capture |
| `POST /api/captures/{id}/copy_channel` | `from_capture`, `from_ch`, `to_ch`, `align` (`start`/`trigger`), `from_trigger`, `to_trigger` | copy a channel from another capture (same rate) |
| `GET /api/sigrok/decoders` | | the protocol library: id, name, kind (`base` / `upper`), chain (lower layers), origin (`sigrok` / `atk-logic` / `custom`), channels, options with descriptions; `custom_dir` |
| `POST /api/sigrok/reload` | | reread the decoder folders (after adding / editing a custom decoder); clears cached results |
| `POST /api/import?name=` | body: `.atkdl` file | open it as a new capture; returns id, rate, samples, trigger, decoders |
| `POST /api/cancel` | | abort the capture in progress and the continuous run |
| `POST /api/settings` | any of `rearm`, `keep` (`all`/`activity`/`uart`), `keep_uart` `{ch, baud, data (hex)}`, `keep_channels`, `stop_after`, `stop_on_activity`, `interval_s` (0 … 86400 s, 0 = back-to-back), `max_captures`, `urbs`, `rle`, `glitch` `{ch: ns}` | update settings |
| `POST /api/record` | `{"on": true, "names": [...]}` | start / stop recording |

### Data

| Method & path | Parameters | Returns |
|---------------|------------|---------|
| `GET /api/captures` | | list of capture metadata (`id`, `seq`, `t`, `dur`, `gap_ms`, `edges[16]`, `l0[16]`, `high[16]`, `session`) |
| `DELETE /api/captures` | | clear memory |
| `GET /api/captures/{id}/wave` | `start`, `end`, `px`, `ch` (comma list) | per channel exact edges or a per-pixel summary |
| `GET /api/captures/{id}/find` | `cond` (JSON, e.g. `{"1":"F"}`), `start`, `end`, `limit` | waveform search: sample positions and total |
| `GET /api/captures/{id}/measure` | `ch`, `t` | level, pulse width, period, duty around sample `t` |
| `GET /api/captures/{id}/stats` | `ch` (comma list, optional) | per-channel statistics (frequency, duty, pulse widths, …) |
| `GET /api/captures/{id}/edges` | `ch`, `start`, `end`, `limit` | exact edges in a window |
| `POST /api/captures/{id}/decode` | `{"decoders": [...]}` | annotations (see [python-library.md](python-library.md#decoders)); decoder type `"auto"`: `{"type": "auto", "name": "Auto", "channels": [2]}` |
| `POST /api/captures/{id}/autodetect` | `{"channels": [0-based], "start", "end", "buses": true}` (all optional; default: channels with edges, whole capture) | protocol detection: `channels` (ranked candidates per channel), `buses`, `best`, `idle`, `ms`, `analysed` — see [python-library.md](python-library.md#protocol-auto-detection-atkautodetect) |
| `POST /api/export` | `{"fmt": "sr"\|"vcd"\|"csv"\|"bin", "ids": [..] \| "all", "names": [...], "decoders": [...]}` | file download |
| `GET /api/recordings` | | saved sessions |
| `POST /api/recordings/load` | `{"name": "20261126-233904"}` | load a session into memory |

Example — take a capture and print decoded UART:

```bash
curl -s -X POST localhost:8080/api/capture; sleep 1.5
ID=$(curl -s localhost:8080/api/captures | python3 -c 'import sys,json; print(json.load(sys.stdin)[-1]["id"])')
curl -s -X POST localhost:8080/api/captures/$ID/decode -H 'Content-Type: application/json' \
  -d '{"decoders":[{"type":"uart","name":"UART","ch":{"rx":1},"baud":115200}]}' \
  | python3 -c 'import sys,json; print("".join(a["text"] for a in json.load(sys.stdin)["ann"]))'
```

### WebSocket `/ws`

Server → client events (JSON):

| `type` | Payload |
|--------|---------|
| `hello` | `status`, `captures`, recent `log` — sent on connect |
| `status` | device state, settings, statistics |
| `capture` | `cap` (metadata), `dropped` (ids evicted from memory), `stats`, `rec_count` |
| `skipped` | a capture discarded by the software trigger |
| `log` | `level`, `text`, `t` |
| `cleared` / `reload` | memory cleared / a recording was loaded (`captures`) |

---

## Architecture

![Software architecture](images/architecture.svg)

* **`webapp/server.py`** (aiohttp). A **worker thread** owns the USB device and runs commands
  from a queue (connect, capture, start/stop, settings, record); in continuous mode it
  captures in a loop. Each capture is converted to 16 edge lists (~50 ms) and stored in a
  ring buffer. Heavy requests (waveform summaries, decoding, exports) run in a thread pool.
  Events reach browsers over the WebSocket.
* **`webapp/static/`** — `index.html`, `style.css`, `app.js`. The waveform is drawn on a `<canvas>`
  from cached summaries; the client fetches a range three times wider than the view so
  panning is instant.
* **`atk/driver.py` / `atk/analysis.py`** — see [python-library.md](python-library.md).

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| Status **error: analyzer 1a86:ffcc not found** | plug in the analyzer; check the udev rule; press **Connect** |
| **connect failed: no identity response** | replug the analyzer and press **Connect**; make sure no other program (ATK-Logic, a second server) has it open |
| Device busy / can't claim interface | another program owns it — close ATK-Logic, `python3 -m atk.record`, legacy scripts or a second server |
| Log shows `capture failed: device memory overflow` | the capture is too fast for USB and too long for the analyzer's memory — shorten it, lower the rate or record fewer channels |
| Log shows `capture failed: incomplete capture` | usually USB bandwidth — avoid other busy devices on the same USB controller; the next capture is unaffected |
| Status pill says **server offline** | the server stopped; the page reconnects automatically when it's back |
| Don't know the baud rate / protocol | **Decoders → detect…**, or right-click the channel name → *Detect protocol* |
| Decoder shows nothing | check the channel assignment and baud rate; zoom in — decoded boxes only get labels when wide enough |
| Thousands of edges, 50 ns glitches, decoded bytes full of errors | no common ground between the analyzer and the target — connect a `G` pin to the target's ground |
