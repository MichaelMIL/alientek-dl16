# Hardware

## The analyzer — ALIENTEK ATK DL16 Plus

<p align="center">
  <img src="images/device_top.png" alt="ATK DL16 top view" width="420">
</p>

| USB-C side | 20-pin channel header |
|:---:|:---:|
| <img src="images/device_usb_side.png" alt="USB-C side" width="380"> | <img src="images/device_header.png" alt="20-pin header" width="460"> |

<sub>Product photos: ATK-Logic User Manual (V1.7), © ALIENTEK, from
<code>/opt/apps/atk-logic/ATK-Logic_en_US.pdf</code> shipped with the vendor software.</sub>

### Specifications (vendor manual, DL16 Plus)

| | |
|---|---|
| Channels | 16 |
| Interface | USB-C, **USB 2.0** |
| Max sample rate — buffer mode | 1 GHz (8 ch) · 500 MHz (16 ch) |
| Max sample rate — stream mode | 100 MHz (3 ch) · 50 MHz (6 ch) · **20 MHz (16 ch)** |
| Hardware memory | 3.5 Gbit |
| Min. pulse width / max. frequency | 2 ns / 200 MHz |
| Input voltage / impedance | −40 … +40 V / 250 kΩ ‖ 15 pF |
| Threshold | −5 … +5 V in 0.1 V steps |
| PWM outputs | 2 × 1 Hz … 20 MHz, fixed 3.3 V |
| Supply | 5 V, max 250 mA |
| Size | 75 × 53 × 12 mm |

The driver supports **1 MHz – 1 GHz** (500 MHz on all 16 channels, 1 GHz on up to 8; every
rate verified against a UART signal, see [reverse-engineering.md §14](reverse-engineering.md#14-phase-12--decoding-the-capture-parameters)):
up to 20 MHz the data streams in real time, above that the analyzer buffers it in its
3.5 Gbit memory. Input threshold (−5 … +5 V), channel selection, the hardware trigger and both
PWM outputs are supported, and no vendor software is needed.

### Indicator LED

| LED | Meaning |
|-----|---------|
| 🔴 **Red** | **not connected** — no app has the analyzer open (ours or ATK-Logic), or it was closed |
| 🟢 **Green** | **connected** — the web app / library / ATK-Logic has it open and is idle |
| 🔵 **Blue** | **capturing** |
| off | power off / firmware update |

The web app's status (`GET /api/status` → `"led"`) and the MCP tool `analyzer_status` report which
colour the LED should show.

The LED follows the FPGA power state, not the USB connection: `0a 87 01` (the vendor's
`fpgaActive`) makes it **green**, `0a 87 00` (`fpgaDormancy`) **red**. Asleep, the FPGA does not
capture (0 data frames until a wake); the PWM configuration survives sleep and wake.

**Keeping it green (fixed 2026-12-03).** The connect ends with `CMD_START`, which is the sleep
command. The FPGA then powers down over about a second, and a wake only sticks at the right
moment: ATK-Logic sends it **0.9 s after** the sleep command and once more 0.1 s later. A wake sent
at once, or after ~1.3 s, is ignored; the LED shows green for a few seconds and turns red although
captures still work (each capture wakes the FPGA itself). Found by replaying ATK-Logic's recorded
connect byte for byte and changing one thing at a time while watching the LED: the extra bytes of
the 510-byte commands and the PWM commands it sends at connect don't matter, the timing does.
Our boot also took the wrong branch: the analyzer keeps repeating its 2048-byte reply to the FPGA
config command, and the driver took the repeats for a capture still running from an earlier
session, sent STOP and the full re-arm, whose wake came too late. Now only chunks other than that
reply count as "still armed". `ATK.close()` sends the sleep command: red after the app stops.

### 20-pin header

```
 PWM0  G   7   6   5   4   3   2   1   0
 PWM1  G  15  14  13  12  11  10   9   8
```

`G` = ground, `0`–`15` = channel inputs, `PWM0` / `PWM1` = PWM outputs. The software names
channel *n* **CH(n+1)**: pin `0` = CH01 … pin `15` = CH16.

### What the device reports

From USB descriptors and the vendor app's log:

| | |
|---|---|
| USB ID | `1a86:ffcc` "ATK-Logic-Analyzer" (VID of QinHeng / WCH) |
| USB | 2.0 High-Speed, vendor-specific interface, bulk EP `0x02` OUT / `0x81` IN, 512-byte packets |
| Power | self-powered descriptor, 250 mA |
| Identity response | application mode, MCU **19**, hardware **2**, Plus; FPGA **222** from the `0x10` reply (match the vendor log) |
| Vendor-app log | `DL16 Plus, 端口:9, 速度:2.0, MFW:19, FFW:222, HFW:2, SFW:0` — model, port, USB speed 2.0, and firmware versions (MFW / FFW / HFW / SFW — presumably MCU, FPGA, hardware and software) |

---

## Test signal: Wemos D1 mini

A known signal was needed to work out the sample format. A Wemos D1 mini sends
`hello world\r\n` on its UART TX pin every 500 ms.

Since 2026-12-03 the D1 mini runs **[firmware/esp_protocols](../firmware/esp_protocols/)**: the
same `hello world` on TX plus 22 protocols on its nine free pins D0-D8 (I²C, SPI, quad SPI,
1-Wire, WS2812, UART variants, CAN, LIN, DMX512, MIDI, IR NEC/RC5/SIRC, DHT11, USB PD, SWD, JTAG,
MDIO, I²S, TDM, PS/2, Wiegand) in five scenes of 3 s — a test bench for the
[protocol auto-detection](autodetect.md); all of them are detected live. Its wiring:

| D1 mini | D4 | D3 | D2 | D1 | TX | D8 | D7 | D6 | D0 | D5 | G |
|---|---|---|---|---|---|---|---|---|---|---|---|
| analyzer | CH01 | CH02 | CH03 | CH04 | CH06 | CH07 | CH08 | CH10 | CH14 | CH15 | G |

Build and upload with `python3 firmware/esp_protocols/build.py --upload /dev/ttyUSB0` (details in
its [README](../firmware/esp_protocols/README.md)). The rest of this section describes the
original single-signal setup (`firmware/esp_hello`), which the early captures and the reference
recording were made with.

![Wiring](images/wiring.svg)

| Item | Detail |
|------|--------|
| Board | Wemos D1 mini — ESP8266EX, 4 MB flash, CH340 USB-serial (`/dev/ttyUSB0`) |
| Firmware | MicroPython v1.29.0 (`ESP8266_GENERIC`) |
| Script | [`firmware/esp_hello/main.py`](../firmware/esp_hello/main.py) |
| Signal | UART0 TX (GPIO1) · 115 200 baud 8N1 · `hello world\r\n` every 500 ms · on-board LED blinks per message |

### Wiring (original setup)

| D1 mini | DL16 header | Software name |
|---------|-------------|---------------|
| TX (GPIO1) | `1` | **CH02** — the decoded signal |
| RX (GPIO3) | `0` | CH01 — idles high (driven by the CH340's TX) |
| G | `G` | — |
| *(jumper)* analyzer `PWM0` | `2` | **CH03** — PWM loop-back test signal |

> **Connect the ground.** Without a common ground the analyzer still captures, but the
> line turns into noise: on CH02 ~5 000 edges per capture with 1-sample (50 ns) glitches
> instead of 78 clean edges, and most decoded bytes have framing errors. While the D1 mini
> is plugged into the same PC by USB, the PC provides the common ground; when it runs from
> a separate supply, the `G` → `G` wire is essential.

### The script

```python
# firmware/esp_hello/main.py — MicroPython on Wemos D1 mini (ESP8266)
import machine, time

uart = machine.UART(0, 115200)
led = machine.Pin(2, machine.Pin.OUT)  # onboard LED (active low) blinks per message

while True:
    led.value(0)
    uart.write(b"hello world\r\n")
    led.value(1)
    time.sleep_ms(500)
```

### Flashing it

```bash
source myenv/bin/activate                      # esptool, mpremote, pyserial are in requirements.txt

esptool --port /dev/ttyUSB0 flash-id           # → ESP8266EX, 4MB
esptool --port /dev/ttyUSB0 --baud 460800 read-flash 0 ALL d1mini_backup.bin   # back up first!
esptool --port /dev/ttyUSB0 erase-flash
esptool --port /dev/ttyUSB0 --baud 460800 write-flash --flash-size=detect 0 ESP8266_GENERIC-20260824-v1.29.0.bin
mpremote connect /dev/ttyUSB0 fs cp firmware/esp_hello/main.py :main.py
mpremote connect /dev/ttyUSB0 reset
```

The MicroPython image comes from <https://micropython.org/download/ESP8266_GENERIC/>.
To put the board's original firmware back:

```bash
esptool --port /dev/ttyUSB0 --baud 460800 write-flash 0 d1mini_backup.bin
```

Because the D1 mini's TX also goes to the PC through the CH340, the signal can be
checked without the analyzer:

```bash
python3 -c "import serial,time; s=serial.Serial('/dev/ttyUSB0',115200,timeout=3); s.dtr=s.rts=False; print(s.read(80))"
# b'hello world\r\nhello world\r\nhello world\r\n…'
```

### Result

![Real capture of the test signal](images/uart_hello.svg)

---

## Photos of your own setup

The device images above are vendor product shots. Photos of the actual bench setup
(analyzer, D1 mini, wiring) can be added as `docs/images/photo_*.jpg` and linked here.
