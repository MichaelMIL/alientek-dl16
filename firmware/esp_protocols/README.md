# Protocol test signals for the Wemos D1 mini

MicroPython firmware that turns the D1 mini (ESP8266) into a protocol generator for testing the
analyzer and its [auto-detection](../../docs/autodetect.md): **22 protocols** (26 signals) on the nine
free pins D0-D8, in five scenes of 3 s each, while TX keeps sending `hello world\r\n` at 115200
8N1 every 500 ms.

| Scene | Protocols (pin → channel on the bench rig) |
|---|---|
| 0 buses | I²C 100 kHz (SCL D1 → CH04, SDA D2 → CH03), SPI mode 0 32 bit (CLK D5 → CH15, MOSI D7 → CH08, MISO D6 → CH10, CS D8 → CH07), 1-Wire (D3 → CH02), WS2812 (D4 → CH01), UART 9600 8E1 (D0 → CH14) |
| 1 single pins | IR NEC (D0), CAN 125 kbit/s (D1), DHT11 (D2), LIN 19200 (D3), DMX512 (D4), USB PD BMC (D5), MIDI (D6), IR RC5 (D7), UART 57600 inverted (D8) |
| 2 debug | SWD (SWCLK D1, SWDIO D2), JTAG (TCK D5, TMS D8, TDI D7, TDO D6), MDIO (MDC D3, MDIO D4), UART 115200 (D0; pairs with TX) |
| 3 audio + input | I²S 16-bit stereo (BCLK D5, WS D6, SD D7), PS/2 (CLK D1, DATA D2), Wiegand 26 (D0 line D3, D1 line D4), IR Sony SIRC (D8), CAN 500 kbit/s (D0) |
| 4 quad + tdm | quad SPI (CLK D5, CS D0, IO0-3 D7 D6 D1 D8), TDM 4 × 16 bit (CLK D3, FRAME D4, DATA D2) |
| always | UART 115200 8N1 `hello world` (TX → CH06) |

Every one of them is found by `atk.autodetect` on a live 20 MS/s capture (and on the PC in
`tests/test_esp_protocols.py`).

## Wiring (bench rig)

| D1 mini | D4 | D3 | D2 | D1 | TX | D8 | D7 | D6 | D0 | D5 | G |
|---|---|---|---|---|---|---|---|---|---|---|---|
| GPIO | 2 | 0 | 4 | 5 | 1 | 15 | 13 | 12 | 16 | 14 | |
| analyzer | CH01 | CH02 | CH03 | CH04 | CH06 | CH07 | CH08 | CH10 | CH14 | CH15 | G |

(Read back from the live captures: each line was found on that channel.)

Other wiring works the same: auto-detection doesn't care which channel a line is on. Only the PC
test uses the table (`CHANNEL` in [scenes.py](scenes.py)).

## Build and upload

```bash
source myenv/bin/activate
python3 firmware/esp_protocols/build.py                         # scene0.bin … in build/
python3 firmware/esp_protocols/build.py --upload /dev/ttyUSB0   # + copy to the board and reset
python3 tests/test_esp_protocols.py                             # check the files on the PC
```

The board needs MicroPython (see [docs/hardware.md](../../docs/hardware.md#flashing-it)); the
upload copies `player.py`, `main.py` and the scene files. To stay on some scenes:

```bash
mpremote connect /dev/ttyUSB0 exec "with open('scene.txt','w') as f: f.write('1 3')" + reset
mpremote connect /dev/ttyUSB0 exec "import os; os.remove('scene.txt')" + reset   # all again
```

The old single-signal script is still in [../esp_hello/](../esp_hello/).

## How it works

| File | Runs on | Role |
|---|---|---|
| [proto.py](proto.py) | PC | one generator per protocol: steps (pins to set/clear, then wait µs) of one burst |
| [scenes.py](scenes.py) | PC | which protocol on which pin, per scene |
| [build.py](build.py) | PC | scenes → binary files (format in its docstring), `--upload` |
| [player.py](player.py) | ESP | loads a scene file and plays it with interrupts off |
| [main.py](main.py) | ESP | radio off, 160 MHz, calibration, scene loop, `hello world` |

The ESP8266 has about 36 KB of RAM for MicroPython and runs Python slowly: generating one USB PD
packet takes ~90 ms, and the generators alone don't fit in memory. So the PC builds every burst
once, and the board only reads a scene file (≤ 8 KB) into one buffer and plays it:

- **Steps** are played by a viper function that writes the GPIO set/clear registers directly
  (GPIO16, D0, through its RTC register) and waits in a busy loop. At start-up the player
  measures the cost of a step, of a GPIO16 write and of a loop pass (as slopes, so the call
  overhead drops out) and converts the files' nanoseconds into loop counts.
- **Clocked streams** (SWD, JTAG, MDIO, I²S, TDM) take one byte per clock instead of two steps:
  data changes with the falling edge, the receiver samples on the rising one.
- **WS2812** goes through `machine.bitstream`.

Timing: asynchronous protocols (UART, CAN, 1-Wire, IR, DHT11, USB PD, DMX512) come out within
about 1 %; clocked buses run 3–16 % slower than nominal (I²C 94 kHz, SPI 419 kHz, SWD 482 kHz),
which doesn't matter to a clocked receiver. GPIO16 is slower to switch (≈ 0.5 µs), so it carries
lines where that doesn't matter (UART, CAN, IR, chip select).
