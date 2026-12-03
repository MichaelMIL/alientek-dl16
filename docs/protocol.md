# ATK DL16 Plus — USB protocol reference

Everything here was derived from USB traces of the vendor app and verified against the
real device (see [reverse-engineering.md](reverse-engineering.md) for how). Byte values
are hex. "Confirmed" = observed and reproduced by our driver; "inferred" = consistent with
all data but not proven.

---

## 1. USB identity

| Field | Value |
|-------|-------|
| VID:PID | `1a86:ffcc` (QinHeng / WCH vendor ID), product string "ATK-Logic-Analyzer" |
| bcdUSB / bcdDevice | 2.00 / 2.00 — runs at **USB 2.0 High-Speed** |
| Configuration | 1 configuration, self-powered, 250 mA |
| Interface 0 | class `0xff` (vendor specific), 2 endpoints |
| EP `0x02` | Bulk OUT, 512-byte packets — **commands** |
| EP `0x81` | Bulk IN, 512-byte packets — **responses and capture stream** |

No control transfers beyond standard enumeration (`GET_DESCRIPTOR`, `SET_CONFIGURATION 1`)
are used.

A Linux udev rule lets normal users open the device:

```bash
echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="ffcc", MODE="0666"' \
  | sudo tee /etc/udev/rules.d/99-atk-logic-analyzer.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
```

## 2. Power-up

No vendor initialisation is needed: after a power cycle the boot sequence in §5 works
directly (verified 2026-11-28). The vendor app's own connect sequence is the same — probe,
`0x10`, two PWM stops — and it never makes USB control transfers. Do **not** call
`set_configuration()` / `clear_halt()` on the device (the first experimental scripts did, and
saw no answers). `atk.driver.ATK.init(allow_atk=True)` keeps an optional fallback that runs
ATK-Logic once.

## 3. Command formats

### 3.1 Short commands — 510 bytes

```
0a <type> [arg] 0b   + padding to 510 bytes
```

Only the first 8 bytes matter (bytes 9+ in vendor traces are uninitialised host memory;
the device ignores them). `CMD_START` additionally uses bytes 8–15.

| Name | Bytes 0–7 | Bytes 8–15 | Response |
|------|-----------|------------|----------|
| `CMD_PROBE` | `0a 81 0b 00 00 00 00 00` | — | `0xFF × 512` while not ready, then identity |
| `CMD_CFG_0` | `0a 87 00 0b 00 00 00 00` | — | ack `0a 87 01 NN` |
| `CMD_CFG_1` | `0a 87 01 0b 00 00 00 00` | — | ack, or the arm-status cycle (§5) |
| `CMD_START` | `0a 87 00 0b 00 00 00 00` | `00 00 00 01 00 08 00 00` | ack → device idle/ready. Actually the vendor's **FPGA sleep** (`fpgaDormancy`; bytes 8–15 are leftovers): LED red, **no captures** (0 data frames until a wake); the PWM configuration is kept. Follow it with `CMD_CFG_1` (`0a 87 01`, **wake**: LED green) |
| `CMD_START_A` | `0a 87 00 0b 00 00 00 00` | `37 00 00 01 00 08 00 00` | vendor re-arm step (optional) |

### 3.2 Long commands — 2048 bytes

Four 512-byte **records** at `0x000`, `0x200`, `0x400`, `0x600`. Each record is
`00 00` + up to 6 bytes + zero padding. **Records 1–3 are not padding** — a command with
zeroed records 1–3 is silently ignored.

Reading the 16-bit words round-robin (record0 word0, record1 word0, record2 word0,
record3 word0, record0 word1, …) gives the logical command:

```
0a  <type>  <len>  <payload: len bytes, last byte always 0b>  <tail: 4 bytes>
```

![2048-byte command layout](images/command_layout.svg)

**Checksum (solved 2026-11-28).** The tail is the vendor's `gCRC32()` — reflected CRC-32
(zlib table) with the register starting at **0** instead of `0xFFFFFFFF`, result inverted —
computed over `[type, len, payload]` only (not the `0a` prefix or `0b` terminator), stored
little-endian. Found by disassembling the (unstripped) vendor binary: `USBControl::Write`,
`gCRC32`, `logic_analyzer_convert_to_device`. `atk.protocol.fpga_command(type, payload)`
builds any command; it reproduces all captured commands byte for byte, and the device
accepts self-built ones (verified with new capture depths).

| Name | Type | Records 0 · 1 · 2 · 3 (bytes after `00 00`) | Payload (de-interleaved) | Meaning |
|------|------|---------------------------------------------|--------------------------|---------|
| `CMD_FPGA` | `10` | `0a 10` · `01 0b` · `38 dd` · `3a c2` | `0b` | GetDeviceData → capability response |
| `CMD_PARAM_EF` = PWM1 stop | `17` | `0a 17 ef` · `02 20` · `0b 40` · `08 ce` | `20 0b` | stop PWM output 1 (see §3.5) |
| `CMD_PARAM_C9` = PWM0 stop | `17` | `0a 17 c9` · `02 10` · `0b ec` · `38 17` | `10 0b` | stop PWM output 0 |
| `CMD_SAMPLE_RATE` | `11` | `0a 11 98 00 0b d0` · `0e 00 00 a0 48 68` · `10 06 86 01 37 00` · `80 96` | `00 10 06 80 96 98 00 00 a0 86 01 00 00 0b` | depth **10 000 000** (`80 96 98 00`), `100 000` (`a0 86 01 00`), 20 MS/s stream |
| `CMD_TRIGGER_CFG` | `12` | `0a 12 ff ff b5 6e` · `0b ff ff 00 00 00` · `ff ff 00 0b 00 00` · `ff ff 0d c2 00 00` | `ff ×8 00 00 0b` | simple trigger: all channels enabled, no condition (§3.3); **starts the capture** |
| `CMD_STOP` | `15` | `0a 15` · `01 0b` · `7d 29` · `4d bf` | `0b` | stop capture |
| `CMD_TYPE_18` | `18` | `0a 18` · `01 0b` · `30 57` · `e3 0a` | `0b` | used in the vendor re-arm (optional) |

The names `EF` / `C9` are historical: they are the last byte of each command's checksum.
Command types from the vendor binary: `0x10` GetDeviceData, `0x11` ParameterSetting,
`0x12` SimpleTrigger, `0x13` StageTrigger, `0x14` SerialTrigger, `0x15` stop, `0x17` PWM.

### 3.3 Simple trigger (`0x12`)

```
payload = 8 bytes: one nibble per channel, channel 2k in the high nibble of byte k
          nibble = 0x8 if the channel is enabled + condition code
        + 2 bytes: collectType == 2, collectType == 3   (both 0 in normal use)
codes:  X (none) 7 · R rising 1 · F falling 2 · C any edge 3 · '1' high 4 · '0' low 0
```

All conditions must hold at once. The pre-trigger amount is the trigger-position field of
`0x11`, and only applies when `0x11`'s buffer flag (`0x80`) is set — otherwise recording starts
at the trigger. Pre-trigger alignment is ±1 frame (16 256 samples). A trigger that never fires
leaves the device waiting; `CMD_STOP` cancels it.

#### 3.3.1 Serial trigger (`0x14`) — DL32 only

Decoded from `SessionController::start` / `triggerStringToByte`:

```
payload = [data ch][width][value u16 LE][clock ch][edge: 1 rising, 0 falling]
          [start condition 16 B][stop condition 16 B]          (38 bytes)
condition = one nibble per channel as in 0x12, zero-padded to 32 channels
            (vendor strings are read backwards: last character = channel 0)
```

Channel numbers get the device's channel offset added (taken as 0 here). It does **not** work on
the DL16 Plus: the vendor code builds `0x13`/`0x14` only for series 1 (`0=DL16, 1=DL32`), and the
manual (§5.12) says advanced triggers support the DL32 only. Live test 2026-11-29, with PWM0 as
clock on CH03 and UART data on CH02: `0x14` never fired (0 frames), including trivially true
1-bit conditions, while `0x12` fired before and after in the same session. Sending `0x12` after
`0x14` just starts a free-running capture. `0x13` was not tested.

### 3.4 Channel selection

The enabled bit (`0x8`) of each nibble in `0x12` selects which channels are recorded. The
device sends **only enabled channels** (data frames carry their real channel number), so the
data volume scales with the number of channels. 1 GHz requires ≤ 8 enabled channels.

### 3.5 PWM outputs (`0x17`)

```
start:  [(ch << 4) + 0x11] [period u32 LE] [high time u32 LE]   in 5 ns ticks
        period = round(200 MHz / freq), high = round(duty × period)
stop:   [(ch + 1) << 4]                                          ch 0 = PWM0, 1 = PWM1
```

Vendor range 1 Hz … 20 MHz, 3.3 V. The two "PARAM" commands of the boot sequence are the
stops for both outputs.

**Send `CMD_CFG_1` first** (the vendor app waits 100 ms after it). Without it the device
silently ignores a PWM command sent outside the capture sequence. Verified with a PWM0 →
channel 2 jumper: 1 kHz … 20 MHz exact (to the 5 ns step), duty within 0.04 %.

## 4. Responses

| Response | First bytes | Notes |
|----------|-------------|-------|
| Not ready | `ff ff ff ff …` (512 B) | Repeat the probe |
| Identity | `0a 81 01 61 01 09 02 00 …` | byte 3 mode (`'a'` application, `'b'` bootloader) · bytes 4–5 MCU version 1·10 + 9 = **19** · byte 6 hardware version **2** · byte 8 level (1 = Plus). Static |
| Ack | `0a 87 01 NN NN NN …` | `NN` = session counter, +1 per exchange, persists across host sessions |
| Capability | `0a 02 10 02 36 00 …` | Reply to `CMD_FPGA`. De-interleaved: `0a 02 0d 00 ff 00` `01 02 10` `02 16` `0b 08` `DL16` `00 0b` — FPGA version 2·100 + 0x16 = **222**, model name; `0b 08` unknown (the vendor computes 1108 from it) |
| Capability repeats | `0d 00 16 0b` · `ff 00 08 44` · `01 02 4c 31` · `0a 02 10 02 36` (repeating) | The capability reply's four interleaved records, sent again and again after `CMD_FPGA` until the host moves on. Long read as "already armed" — it isn't (corrected 2026-12-03) |

## 5. Boot sequence

```
(data still arriving?        a capture from a killed session is streaming: CMD_STOP, drain)
CMD_PROBE                    repeat until identity (0xFF = not ready)
CMD_PROBE_7                  (byte 8 = 7, as ATK-Logic) → 1 reply
CMD_CFG_0, CMD_CFG_1         → 2 acks
CMD_FPGA                     → capability (repeated: read one, ignore the rest)
   ├─ normal:                wait ~300 ms, PWM1 stop, PWM0 stop, 30 ms, CMD_START (= sleep) → ack,
   │                         CMD_CFG_1 (wake) 0.9 s after CMD_START, CMD_CFG_1 again 0.1 s later
   └─ capture still running  (chunks other than the capability reply, e.g. after a crash):
                             CMD_STOP, drain, then the vendor re-arm:
                             CMD_START_A, 1.7 s, CMD_CFG_1, PWM1 stop, PWM0 stop, TYPE_18, CMD_START,
                             wakes as above
→ device idle, FPGA awake (LED green = connected; red = not connected, blue = capturing)
```

This is ATK-Logic's connect (recorded with `tools/usblog`, replayed byte for byte). The timing of
the wake matters: sent at once after `CMD_START`, or later than ~1.3 s, it is ignored and the LED
goes red a few seconds later (captures still work). Until 2026-12-03 the repeated capability reply
was taken for a running capture, so every boot took the re-arm branch.

## 6. Capture sequence

![Boot and capture sequence](images/capture_sequence.svg)

```
CMD_CFG_1                    → ack (or arm-status cycle)
CMD_SAMPLE_RATE (0x11)
  host: queue ≥ 30 × 16 KB bulk IN transfers NOW
CMD_TRIGGER_CFG (0x12)       → stream starts immediately (~40 MB/s for ~0.5 s)
… read until 0x060a idle frames appear after the data frames …
CMD_STOP (0x15)              → drain remaining 0x060a frames
→ device idle; next capture can start immediately with CMD_CFG_1
```

**Re-arm.** After `CMD_STOP` the device accepts the next `CMD_CFG_1 → 0x11 → 0x12`
immediately (confirmed). The vendor's longer re-arm (`CMD_START_A`, 1.7 s wait, …) is not
needed. Back-to-back captures take 0.65–0.69 s each, i.e. ~72–77 % time coverage.

**Transfer timing matters.** If only one IN transfer is in flight at a time, the device
aborts the capture after ~48 KB (FIFO overflow). Keep ~32 transfers queued (libusb async).

## 7. Stream format

![Stream frame format](images/stream_frame.svg)

### 7.1 Frames

The stream is a sequence of **2048-byte frames**, each four 512-byte sectors with 16-bit
words interleaved round-robin, exactly like commands. After de-interleaving:

| Offset | Size | Field |
|--------|------|-------|
| 0 | 2 | type (LE): `0x040a` first frame, `0x030a` second, `0x010a` data, `0x060a` idle / end |
| 2 | 2 | `len` (LE): `0x07f2` = 2034 for full data frames, `0x0152` = 338 for the last frame of each channel |
| 4 | 2 | channel `0 … 15` |
| 6 | `len − 2` | samples |
| 6 + len − 2 | 2 | trailer `00 0b` |

### 7.2 Order

```
0x040a, 0x030a,
16 × 615 full data frames   (channel 0, 1, … 15, 0, 1, … — one frame per channel in rotation)
16 short data frames        (one per channel)
0x060a idle frames until CMD_STOP
```

Header byte 6 of the first `0x060a` frame after the data is a status: `00` = complete, **`01` =
memory overflow**. The capture was too fast for USB and too long for the memory, and only
part of the data was sent: 100 MS/s × 16 channels × 600 M samples delivered 60 492 of 590 560 frames.
The driver reports this as "device memory overflow".

= **9 856 data frames per capture**, always.

### 7.3 Samples

* 1 bit per sample, **LSB first** within each byte.
* Per channel: 615 × 2032 + 336 = 1 250 016 bytes. The first **1 250 000 bytes =
  10 000 000 samples** are real; the last 16 bytes are `0x55` / `0xAA` padding.
* **Sample rate** — set by the rate index in command `0x11`; the captured vendor default is
  20 MS/s × 10 M samples = **500 ms**. Indices measured on hardware (all 16 channels):

  | index | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 |
  |-------|---|---|---|---|---|---|---|---|---|----|----|----|----|----|
  | MHz | 1 | 2 | 4 | 5 | 10 | 20 | 25 | 40 | 50 | 100 | 200 | 250 | 500 | 1000 (≤ 8 ch) |

  Indices 0 and 15 fall back to 500 MHz.

  While rate × channels ≤ 320 MS/s (20 MS/s × 16, 50 MS/s × 6, 100 MS/s × 3) the stream is real
  time and its length is not limited by the device (1 G samples × 16 channels verified lossless);
  otherwise it goes through the device memory, but the device **keeps sending while it records**,
  so only the shortfall against the USB rate has to fit: `atk.protocol.max_depth()` assumes
  30 MB/s drain and 3.5 Gbit memory. Verified at those limits, every PWM edge exact
  (2026-12-02): 25 MS/s × 16 = 547 M samples (21.9 s), 50 MS/s × 16 = 312 M, 50 MS/s × 8 = 1.09 G,
  500 MS/s × 16 = 226 M, 1 GS/s × 8 = 451 M. With a pre-trigger (buffer flag) the whole capture must
  fit in the memory (3.5 Gbit / channels).
* **Depth** — any number of samples; the device pads each channel to a multiple of 16 bytes
  with `0x55`/`0xAA` (also the unused bits of the last byte), so keep depths a multiple of 8.
* Channel numbers 0–15 match the pin labels printed on the device; the software calls them
  CH01–CH16.

Minimal parser (numpy):

```python
import numpy as np

def split_channels(raw: bytes):
    n = len(raw) // 2048
    fr = np.frombuffer(raw[:n * 2048], np.uint8).reshape(n, 4, 256, 2)
    w = fr.transpose(0, 2, 1, 3).reshape(n, 2048)           # de-interleave words
    typ = w[:, 0] | w[:, 1].astype(np.uint16) << 8
    ln  = w[:, 2] | w[:, 3].astype(np.uint16) << 8
    ch  = w[:, 4] | w[:, 5].astype(np.uint16) << 8
    parts = [[] for _ in range(16)]
    for i in np.nonzero(typ == 0x010a)[0]:
        parts[ch[i]].append(w[i, 6:6 + ln[i] - 2])          # drop 00 0b trailer
    packed = [np.concatenate(p)[:1_250_000] for p in parts]
    return [np.unpackbits(p, bitorder="little") for p in packed]   # 10 M samples each
```

### 7.4 Roll mode — gap-free streaming

The second trailer byte of `0x12` (the vendor's collect type 3, "roll") makes the device stream
**until `CMD_STOP`**, independent of the depth in `0x11`; buffer flag off. Same frames as a normal
capture (`0x040a`, `0x030a`, data frames per channel in rotation, `0x060a` after STOP). Verified
2026-12-02 on FPGA 222 (its release note: "Support roll mode"): 10 s at 20 MS/s on 16 channels,
40 MB/s, every PWM edge exact; 6 s at 1 MS/s. Streams only while rate × channels ≤ 320 MS/s.
The manual's "DL32 only" predates FPGA 222.

### 7.5 RLE captures (flags `0x80 | 0x40` in `0x11`)

Verified on the DL16 Plus, 2026-11-29. Same frames, but each channel's payload is a sequence of

```
[count u8][value u8]     value = 8 samples (LSB first), repeated count (1 … 255) times
                         count 0 = padding
```

* Data frames: as many as needed (80 instead of 9 856 for 10 M quiet samples). `0x050a` progress
  frames are streamed during the acquisition and can be dropped.
* Free-running: every channel holds depth/8 + 1 bytes. With a pre-trigger, channels carry
  different amounts of surplus data (tens of thousands of samples or more) **at the start**:
  align them at the **end** and keep the last `depth` samples. The trigger is then 1–7 samples
  before its nominal position (normal buffer mode: up to ±1 frame).
* `depth` may exceed the normal ≈218 M samples: 400 M at 20 MS/s and 1 G at 100 MS/s came back
  complete, with every edge of a 1 kHz PWM signal exact.
* Memory full: the device stops early at ≈500 MB of compressed data (one channel with 20 MHz
  at 500 MS/s: ≈ 4 s). Channel lengths then differ by up to 2 M samples, and channels are
  **still aligned at their end**. Verified 2026-12-02 with two floating inputs that pick up the
  same noise (edges within 1–2 samples of each other). Their lengths differed by 475 688 samples.
  The most common edge offset was exactly that difference, and it stayed constant across the
  capture. 60 % of edges matched within 3 samples when aligned at the end, 0.4 % when aligned at
  the start. Repeated with one 20 MHz PWM (30 % duty) wired to two channels, which also filled the
  memory (1.12 G samples at 500 MS/s). Their lengths differed by 8 584 samples. Aligned at the
  end, 99.5 % of edges coincided exactly, in every quarter of the capture; aligned at the start,
  0 %.
* Worst case is 2 bytes per 8 samples, i.e. fast signals take twice the space.

## 8. Unknowns

| Item | Status |
|------|--------|
| 4-byte command tail | **solved** — vendor `gCRC32` (§3.2) |
| `0x11` fields | **solved** — flags, threshold, rate index, depth, trigger position (§7.3, [reverse-engineering.md §14](reverse-engineering.md#14-phase-12--decoding-the-capture-parameters)) |
| Simple trigger, channel selection, PWM | **solved** (§3.3–3.5) |
| Power-up init | **not needed** (§2) |
| Stage / serial triggers (`0x13`, `0x14`) | DL32 only; `0x14` decoded, never fires on the DL16 Plus (§3.3.1) |
| RLE | **solved** (§7.5), including channel alignment after memory-full |
| Roll mode | **solved** (§7.4), works on the DL16 Plus with FPGA 222 |

## 9. `.atkdl` session files

The vendor software saves sessions as zip archives (worked out from its sample files, now in
[`data/vendor_samples/`](../data/vendor_samples/)):

| Member | Content |
|--------|---------|
| `<ch>/0-<k>.bin` | block *k* of channel *ch*: 1 MiB of packed samples, LSB = earliest, i.e. samples k·8 Mi … (k+1)·8 Mi − 1. **Blocks without an edge are left out**; they continue the surrounding level. The last block is padded with the last level |
| `channel.ini` (root) | `key=value`: `SessionName`, `SamplingFrequency` (**kHz**), `SamplingDepth` (planned), `TriggerSamplingDepth` (pre-trigger samples), `Decodes` (ids of the decoder files), optional `CollectDate` / `TriggerDate` (`yyyy-MM-dd hh:mm:ss.zzz`), `GlitchRemoval`, `MaxUnitRecord` |
| `<ch>/channel.ini` | `Channel <ch>` (name), a number (0 or 2), the **sample count**, then 320 lines `0,0` |
| `set.ini` | `[DL16 Plus]` section: `channelsSet` (enable, trigger per channel), `settingData` (`setHz` sample rate, `setTime` ms, `thresholdLevel` V, `triggerPosition` %, `isBuffer`, `RLE`), PWM, colours |
| `vernier.ini` | markers: `Trigger,<colour>,<position in ns>,` |
| `<number>` | one file per protocol decoder: libsigrokdecode settings (decoder id, channel map, options) as JSON |

`atk/atkdl.py` reads and writes this format; `AtkdlFile.our_decoders()` turns the decoder files
into `atk.analysis` decoders. The stored settings are not always right: the SPI sample says mode 2,
but the signal is mode 3.
