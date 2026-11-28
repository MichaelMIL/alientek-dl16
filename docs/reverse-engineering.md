# Reverse-engineering the ATK DL16 Plus USB protocol

This is the story of how the protocol of the ALIENTEK **ATK DL16 Plus** logic analyzer
(USB `1a86:ffcc`) was worked out from USB traffic captures, to the point where a pure
Python driver can boot the device, capture all 16 channels at 20 MS/s and decode the
signals — without the vendor software doing the capture.

The final protocol is written up as a reference in [protocol.md](protocol.md). This
document explains **how** each piece was found, including the dead ends, because the
wrong turns are as instructive as the right ones.

![Software architecture](images/architecture.svg)

---

## Contents

1. [Goal and starting point](#1-goal-and-starting-point)
2. [Tooling](#2-tooling)
3. [Phase 1 — sniffing the boot sequence](#3-phase-1--sniffing-the-boot-sequence)
4. [Phase 2 — the device that would not answer](#4-phase-2--the-device-that-would-not-answer)
5. [Phase 3 — boot works, but no data](#5-phase-3--boot-works-but-no-data)
6. [Phase 4 — the live-capture trace](#6-phase-4--the-live-capture-trace)
7. [Phase 5 — the zero-filled commands](#7-phase-5--the-zero-filled-commands)
8. [Phase 6 — 48 KB and then silence](#8-phase-6--48-kb-and-then-silence)
9. [Phase 7 — decoding the stream format](#9-phase-7--decoding-the-stream-format)
10. [Phase 8 — a known test signal](#10-phase-8--a-known-test-signal)
11. [Phase 9 — bit order, trailer and sample rate](#11-phase-9--bit-order-trailer-and-sample-rate)
12. [Phase 10 — continuous capture](#12-phase-10--continuous-capture)
13. [Open problem — the command checksum](#13-open-problem--the-command-checksum)
14. [Timeline](#14-timeline)
15. [Lessons learned](#15-lessons-learned)

---

## 1. Goal and starting point

* **Device:** ALIENTEK ATK DL16 Plus — 16 channels, USB-C (USB 2.0), FPGA based.
  See [hardware.md](hardware.md).
* **Vendor software:** `ATK-Logic` (a Qt app installed to `/opt/apps/atk-logic/`).
* **Goal:** a Python driver that talks to the device directly: boot it, capture, and get
  the samples out, then build useful tooling on top.

Nothing about the protocol was documented. The only information source was the USB
traffic between ATK-Logic and the device.

## 2. Tooling

| Tool | Used for |
|------|----------|
| `usbmon` + Wireshark / `tshark` | Capturing USB traffic while ATK-Logic runs (`usbmon3` = the bus the analyzer is on) |
| `pcap_to_json.py`, `pcap_fields.py`, `pcap_dump.py` | Dumping captures to JSON / TSV / hex for grepping and diffing |
| Python + `pyusb`, later `libusb1` | Replaying commands and experimenting with the live device |
| `numpy` | Fast analysis of multi-megabyte captures |
| A Wemos D1 mini (ESP8266) | A **known** test signal — `hello world` over UART every 500 ms ([hardware.md](hardware.md#test-signal-wemos-d1-mini)) |
| PulseView | Independent check of the decoded samples |

Recording a trace:

```bash
sudo modprobe usbmon
tshark -i usbmon3 -w data/usb_captures/atk_live_capture.pcapng &
# start ATK-Logic, connect, press Start, let it run a few seconds, stop
kill %1
```

Extracting just the bulk command/response flow for the analyzer (device address 14 in
that trace; `urb_type` 83 = `'S'` submit, 67 = `'C'` complete):

```bash
tshark -r data/usb_captures/atk_live_capture.analyzer.pcapng \
  -Y 'usb.device_address==14 && usb.transfer_type==0x03 &&
      ((usb.endpoint_address==0x02 && usb.urb_type==83) ||
       (usb.endpoint_address==0x81 && usb.urb_type==67))' \
  -T fields -e frame.number -e frame.time_relative -e usb.endpoint_address \
            -e usb.data_len -e usb.capdata
```

> **Published traces are filtered.** `usbmon` records the whole bus, including keyboards
> and mice. The traces in `data/usb_captures/` (`*.analyzer.pcapng`) keep only the analyzer's
> traffic: `tshark -r raw.pcapng -Y 'usb.device_address==14' -w out.analyzer.pcapng`.
> Do the same before sharing your own captures.

Collapsing identical consecutive packets (`uniq -c`) turns tens of thousands of frames
into a readable conversation of a few dozen lines. That was the single most useful
trick of the whole project.

## 3. Phase 1 — sniffing the boot sequence

The first traces (`data/usb_captures/boot_sequence_1.analyzer.pcapng`, `boot_sequence_2.analyzer.pcapng`) covered
ATK-Logic connecting to the device. The device has one vendor-specific interface with two
bulk endpoints: **EP 0x02 OUT** for commands and **EP 0x81 IN** for responses and data.

The boot conversation fell into clear phases:

```
CMD_PROBE      0a 81 0b 00 …   (510 B)  → 0xFF × 512 while not ready, then identity
identity       0a 81 01 61 01 09 02 00          revision 'a', firmware 9.2
CMD_CFG_0/1    0a 87 00 0b / 0a 87 01 0b        → 2 acks: 0a 87 01 NN
CMD_FPGA       2048-byte command, type 0x10     → capability 0a 02 10 02 36 …
CMD_PARAM_EF / CMD_PARAM_C9   2048 B, type 0x17 (no response)
CMD_START      0a 87 00 0b …                    → ack
```

Observations from diffing the two boot traces:

* **510-byte commands only carry 8 meaningful bytes.** Bytes 8–509 differed between
  sessions and looked like pointers (`… c4 77 00 00 70 65 00 30 …`) — uninitialised host
  buffer contents. The device ignores them.
* **`0xFF × 512` means "not ready, ask again".**
* The `0a 87 01 NN` acks carry a counter `NN` that increments with every exchange and
  survives across program runs — a session counter inside the device.
* Every response was byte-identical across sessions, which strongly suggested the
  2048-byte commands could simply be replayed.

## 4. Phase 2 — the device that would not answer

The first Python replay (`boot.py`, now in [`legacy/`](../legacy)) wrote commands successfully but **every IN read timed
out** — not even the `0xFF` "not ready" answer came back.

The breakthrough was noticing that an older log (`data/samples/start_capture.txt`) *did* show `0xFF`
responses — and it had been recorded right after ATK-Logic had been running. Hypothesis:
**the FPGA needs a vendor initialisation once per power-up**, and ATK-Logic does it.

Test: launch ATK-Logic, wait until it reports the device connected, then close it and run
the Python boot. It worked — with one twist. Closing ATK-Logic normally (or with
`SIGTERM`) de-initialises the device again. **Killing it with `SIGKILL`** leaves the FPGA
initialised. ATK-Logic prints a log line when it is connected:

```
设备连接成功:DL16 Plus,端口:9,速度:2.0,MFW:19,FFW:222,HFW:2,SFW:0
("device connected successfully: DL16 Plus, port 9, speed 2.0, MFW 19, FFW 222, …")
```

So the init step became: start ATK-Logic, wait for `设备连接成功`, `SIGKILL` it. That is
automated in `atk.driver.run_atk_init()`, and `ATK.init()` only does it when the device
does not answer the probe (i.e. once after each power-up). It also revealed the device runs
at **USB 2.0** (`速度:2.0`), which matters later.

What the vendor app actually uploads during that init is still unknown — it was not
needed once the SIGKILL trick worked.

## 5. Phase 3 — boot works, but no data

With the FPGA initialised the full boot sequence ran and `CMD_START` was acknowledged —
then nothing. The device stayed silent for 30+ seconds.

Two wrong conclusions were drawn at this point, both corrected later:

1. **The `0d 00 16 0b` blocks were thought to be capture data.** They showed up after
   `CMD_FPGA` (~490 KB of them) and were interpreted as a replay of ATK's previous capture.
   In fact they are a 4-block **arm-status readback** (`0d 00 16 0b`, `ff 00 08 44`,
   `01 02 4c 31`, `0a 02 10 02 36`) that a device which is *already armed* emits.
2. **Command types `0x11` and `0x12` were labelled "phantom"** because they appeared in no
   capture. They appeared in no capture because the boot-only traces never pressed
   *Start*.

The missing piece was obvious in hindsight: a trace of ATK-Logic doing a real capture.

## 6. Phase 4 — the live-capture trace

`data/usb_captures/atk_live_capture.analyzer.pcapng` (21 MB) recorded ATK-Logic booting, capturing for
about half a second, stopping and re-arming. Collapsed with `uniq -c` the post-boot part
reads:

```
t=17.50  OUT 0a 87 01 0b                   CMD_CFG_1   (user pressed Start)
         IN  12 × 512 B arm-status cycle   0d 00 16 0b / ff 00 08 44 / 01 02 4c 31 / 0a 02 10 02 36
t=17.72  OUT 00 00 0a 11 98 00 0b d0 …     type 0x11
         host queues ~30 × 16384-byte IN transfers
t=17.79  OUT 00 00 0a 12 ff ff b5 6e …     type 0x12
         IN  1 × 16 KB  0a 04 …            ← stream starts immediately
         IN  1232 × 16 KB 0a 01 …          ← ~20 MB of sample data
         IN  43 × 16 KB  0a 06 …
t=18.30  OUT 00 00 0a 15 …                 type 0x15  (stop)
t=18.36  OUT 0a 87 00 0b, byte8 = 0x37     re-arm …
t=20.08  OUT CFG_1, 0x17 ef, 0x17 c9, 0x18, 0a 87 00 0b
```

So capture needs **CFG_1 → 0x11 → 0x12**, the data arrives as **16 KB bulk transfers**, and
**0x15** stops it. `boot.py` already sent 0x11 and 0x12 by then (added between sessions)
— yet the device stayed silent. Why?

![Boot and capture sequence](images/capture_sequence.svg)

## 7. Phase 5 — the zero-filled commands

Dumping the *full* 2048 bytes of each command, instead of the first 16, gave the answer.
Every 2048-byte command is **four 512-byte records**, at offsets `0x000`, `0x200`, `0x400`
and `0x600`, each starting `00 00` followed by up to 6 payload bytes:

```
type 0x11:  rec0  00 00 0a 11 98 00 0b d0
            rec1  00 00 0e 00 00 a0 48 68
            rec2  00 00 10 06 86 01 37 00
            rec3  00 00 80 96 00 00 00 00
```

`boot.py` built `CMD_FPGA` correctly (someone had noticed its four values earlier), but
**every other 2048-byte command only filled record 0 and zero-padded records 1–3**. The
device silently ignores such commands.

The fix was a helper that builds all four records, with the values copied verbatim from
the trace and verified byte-for-byte against the pcap:

```python
def _cmd2048(*records: str) -> bytes:
    out = b""
    for r in records:
        body = bytes.fromhex(r)
        out += b"\x00\x00" + body + bytes(510 - len(body))
    return out

CMD_SAMPLE_RATE = _cmd2048("0a 11 98 00 0b d0", "0e 00 00 a0 48 68",
                           "10 06 86 01 37 00", "80 96")
```

All values were identical in all three traces, so they are constants.

![2048-byte command layout](images/command_layout.svg)

Reading the 16-bit words **round-robin across the records** (r0w0, r1w0, r2w0, r3w0,
r0w1, …) turns each command into a clean byte stream:

```
0a  11  0e  | 00 10 06 80 96 98 00 00 a0 86 01 00 00 0b |  d0 48 68 37
magic type len          payload (14 bytes)                 4-byte tail
```

`80 96 98 00` is little-endian **10 000 000** — the sample depth. This framing
(`0a type len payload tail`, payload always ending in `0b`) holds for every command type
and turned out to be exactly how the *data* stream is framed too.

## 8. Phase 6 — 48 KB and then silence

With correct commands the first hardware run got further — and revealed a second bug:
after a replug following the ATK `SIGKILL`, the device came up **already armed**, and
`boot.py`'s branch for that case ran ATK's re-arm sequence but **never sent the Phase 7
trigger** (CFG_1 → 0x11 → 0x12). After moving Phase 7 into a shared `arm_stream()`, the
device finally streamed: `0a 04 …` and then 16 KB blocks — but only **about 48 KB**, and
then nothing.

The trace explained it. ATK-Logic keeps **~30 IN transfers queued** while streaming; the
pyusb reader thread had **one synchronous read in flight at a time**. At ~40 MB/s on a
USB 2.0 link, the gaps between reads are enough for the device's FIFO to overflow, and it
aborts the capture.

![One blocking read vs. queued transfers](images/reader_comparison.svg)

The fix was libusb's asynchronous API (`pip install libusb1`): submit 32 × 16 KB transfers
before sending 0x12 and resubmit each one from its completion callback. Result on the first
try: **21.4 MB in ~1 s, zero transfer errors**, and exactly the 1232 × 16 KB of data frames
ATK-Logic got.

## 9. Phase 7 — decoding the stream format

The stream uses the same structure as the commands: **2048-byte frames made of four
512-byte sectors with 16-bit words interleaved round-robin**. The first three words are a
header:

| word | meaning | values seen |
|------|---------|-------------|
| 0 | frame type | `0x040a` first, `0x030a` second, `0x010a` data, `0x060a` idle/end |
| 1 | payload length | `0x07f2` (2034); `0x0152` (338) in the last frame of each channel |
| 2 | **channel number** | `0 … 15` |

Word 2 was first read as a frame sequence number. It counted 0–15 and wrapped, with
exactly **615 "discontinuities" in 9 856 frames** — 9 856 / 16 = 616 groups, so 615
wraparounds and **no lost frames**. Then it clicked: it is the **channel**. Data is sent
channel-major, one frame per channel in rotation:

```
0a04  0a03  [ch0 ch1 … ch15] × 615  [ch0 … ch15 short]  0a06 0a06 …
```

9 840 = 16 × 615 full frames plus 16 short ones → 9 856 data frames, the same count in
every capture. The device sends a **fixed amount of data per capture**, set by the
0x11 depth parameter.

![Stream frame format](images/stream_frame.svg)

## 10. Phase 8 — a known test signal

Format guesses need a ground truth. A Wemos D1 mini (ESP8266) was flashed with
MicroPython and a three-line script that sends `hello world\r\n` at 115 200 baud every
500 ms on its TX pin (`firmware/esp_hello/main.py`). Its TX pin went to analyzer channel 1 (CH02 in
software), its RX pin to channel 0. The board's original flash was backed up first
(`d1mini_backup.bin`). Details in [hardware.md](hardware.md).

![Wiring](images/wiring.svg)

## 11. Phase 9 — bit order, trailer and sample rate

**The trailer.** The first decode split the payload by channel and found CH01 and CH02
idling high — but *every* channel, even unconnected ones, showed ~2 591 edges. Looking at
which byte positions were non-zero in a flat channel showed the culprit: every full data
frame ends in **`00 0b`** — the same terminator the commands use. It is not sample data.
Samples per frame are therefore **`len − 2`** bytes:

```
615 × 2032 + 336 = 1 250 016 bytes per channel
                 = 10 000 128 samples  ≈ the 10 000 000 depth in command 0x11
```

The last 16 bytes are `0x55` / `0xAA` padding. After removing both, unconnected channels had
exactly **zero** edges.

**Bit order.** Decoding CH02 both ways settled it immediately:

* **LSB-first:** pulse widths were clean multiples of **173.6 samples**
  (694, 174, 173, 347, 521 …).
* MSB-first: a mess of 1–7-sample slivers.

**Sample rate.** At 115 200 baud one bit is 1/115 200 s, so

```
173.6 samples/bit × 115 200 bit/s = 20.0 MS/s
```

Decoding with that rate printed `hello world\r\n`. The first run of pulses — 694 samples
low, then 174 high — is the start bit plus 0x68's three low bits, then its first high
bit: `'h'`. With 10 M samples per channel at 20 MS/s, **one capture covers 500 ms**.

The vendor manual later confirmed it: the DL16 Plus spec sheet lists **"Stream: 20 MHz
(16 ch)"** over USB 2.0. This driver uses the device's *stream* mode.

![Real UART capture with bit-level decode](images/uart_hello.svg)

**Cross-check with PulseView.** The samples were exported to sigrok's `.sr` format and
opened in PulseView, which shows the same waveform. (A first attempt with VCD failed for two
reasons: `$timescale 50 ns` is invalid — VCD only allows 1, 10 or 100 of a unit — and
PulseView's VCD import has no sample rate, so protocol decoders refuse to run.)

![PulseView opening an exported .sr](images/pulseview_sr.png)

## 12. Phase 10 — continuous capture

ATK's own re-arm after a stop is long: `0a 87 00 0b` with byte 8 = `0x37`, wait **1.7 s**,
CFG_1, 0x17 ef, 0x17 c9, 0x18, start. Replaying it gave reliable back-to-back captures, but
at **3.5 s per 500 ms capture**. Systematically removing pieces, with 2–4 captures each and a
check that every capture was complete and contained the expected message:

| re-arm variant | result | time / capture |
|----------------|--------|----------------|
| vendor sequence (1.72 s settle) | ✅ | 3.52 s |
| settle 0.2 s | ✅ | 1.96 s |
| settle 0 s | ✅ | 1.77 s |
| **STOP only, no re-arm at all** | ✅ | 1.03 s |
| STOP only + 30 ms drain timeouts | ✅ | **0.65–0.69 s** |

So after `0x15` the device is ready for the next CFG_1 → 0x11 → 0x12 right away. At
0.65–0.69 s per capture the analyzer records **~72–77 %** of the time (500 ms windows with
~150–200 ms gaps). Gap-free capture is not possible this way: 16 channels × 20 MS/s =
40 MB/s, which is already the practical limit of USB 2.0.

## 13. Open problem — the command checksum

Every command ends in a 4-byte tail after its payload. Two commands differing in a single
payload bit (`0x17` with payload `20 0b` vs `10 0b`) have completely different tails, which
is what a CRC does. The following were tried against all seven known commands, with no
match:

* CRC-32 polynomials `04C11DB7`, `1EDC6F41`, `741B8CD7`, `814141AB`, `A833982B`,
  `32583499`, `000000AF`, `5D6DCB`
* init `0` / `FFFFFFFF`, reflected / non-reflected input and output, xorout `0` / `FFFFFFFF`
* computed from byte 0, 1, 2 or 3 of the de-interleaved stream
* tail read little- and big-endian, with and without 16-bit word swapping

**Consequence:** only the exact commands seen in traces can be sent, so sample rate
(20 MS/s), depth (10 M samples) and trigger (none) are fixed. Ideas for cracking it:

1. Record ATK-Logic traces at several different sample rates and depths and compare the
   0x11 commands. Pairs differing in one field are ideal for CRC reverse-engineering tools
   (e.g. `reveng`, `crcbeagle`).
2. Look for the routine in the vendor app's libraries (`/opt/apps/atk-logic/lib`) —
   search for CRC tables or for the constant `0x0b` terminator handling.
3. Try CRCs computed over 32-bit words (as STM32-style hardware CRC units do) and over the
   *interleaved* rather than the de-interleaved layout.

## 14. Timeline

| When | Milestone |
|------|-----------|
| 2026-04-17 | First connection tests and USB captures; `pcap_*` export tools |
| 2026-04-18 | Boot-sequence traces analysed — 6 phases; reads time out without the vendor app |
| 2026-04-18 | FPGA-init hypothesis → ATK `SIGKILL` trick; udev rule; boot works |
| 2026-04-19 | `0d 00 16 0b` misread as data; 0x11 / 0x12 wrongly labelled "phantom"; live-capture trace recorded |
| 2026-11-26 | Live trace analysed; 4-record command bug fixed; first stream from the device |
| 2026-11-26 | Async libusb reader → complete 21 MB captures with zero loss |
| 2026-11-26 | Frame format, channel interleave, `00 0b` trailer, LSB-first, 20 MS/s — `hello world` decoded |
| 2026-11-26 | `.sr` / `.vcd` export, PulseView verified; driver class; STOP-only re-arm (0.65 s/capture) |
| 2026-11-26 | Web app, decoders (UART/SPI/I²C), recorder |

## 15. Lessons learned

* **Capture the thing you want to reproduce.** The boot-only traces could never show how
  a capture starts; one live-capture trace answered almost everything.
* **Look at whole packets.** Printing the first 16 bytes hid the one fact that mattered
  — that records 1–3 of every 2048-byte command were non-zero.
* **"Not in the capture" ≠ "doesn't exist".** The "phantom" commands were simply outside
  what had been captured.
* **Timing is part of the protocol.** The same bytes worked or failed depending on whether
  enough IN transfers were queued.
* **Use a known signal.** A cheap microcontroller board printing `hello world` settled the
  bit order, the trailer and the sample rate in minutes.
* **Name things after you understand them.** `CMD_PARAM_EF` was named after a byte that
  turned out to be part of its checksum.
