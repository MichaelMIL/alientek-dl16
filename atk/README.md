# `atk/` — Python library

The reusable core: talk to the ATK DL16 Plus over USB and work with the captured data.
Depends only on `numpy` and `libusb1`.

| Module | Purpose |
|--------|---------|
| `protocol.py` | Command payloads (verbatim from vendor USB traces) and response parsers |
| `driver.py` | `ATK` class — boot, capture (rate, depth, threshold, channels, hardware trigger), PWM, fast re-arm |
| `analysis.py` | Edge-list signals, statistics, UART / SPI / I²C decoders, `.sr` / `.vcd` / `.csv` export |
| `recordings.py` | Capture container and the on-disk recording format (`data/recordings/`) |
| `record.py` | Headless recorder CLI: `python3 -m atk.record --uart 2:115200` |

```python
from atk.driver import ATK
from atk import analysis as A

with ATK() as dev:
    dev.init()
    cap = dev.capture()                      # 16 ch × 10 M samples @ 20 MS/s (default)
    fast = dev.capture(sample_rate=250_000_000, depth=50_000_000)   # 200 ms at 250 MS/s
    trig = dev.capture(trigger={1: "F"}, trigger_position=0.1)        # wait for CH02 falling edge
    dev.pwm(0, 1000, 25)                                             # 1 kHz, 25 % on PWM0
sigs = A.signals_from_packed(cap.packed)
print("".join(a["text"] for a in A.decode_uart(sigs[1], cap.rate, 115200)))
```

Full API: [docs/python-library.md](../docs/python-library.md).
