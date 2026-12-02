"""Decoders and the .atkdl reader/writer on real captures from the vendor
(data/vendor_samples). Run: python3 tests/test_vendor_samples.py"""
import io, os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from atk import analysis as A, atkdl as K

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "vendor_samples")


def load(name):
    return K.read_atkdl(os.path.join(DIR, name))


def run(d, dec=None):
    return A.run_decoders(d.signals, d.rate, dec or d.our_decoders(sigrok=False))


def data(ann, row=None):
    return [a for a in ann if a["kind"] == "data" and (row is None or a["row"] == row)]


def test_uart():
    d = load("uart_tx_115200.atkdl")
    ann = run(d)
    assert not [a for a in ann if a["kind"] == "err"]
    assert "".join(chr(a["val"]) for a in data(ann)) == "ALIENTEK" * 7


def crc16_modbus(b):
    c = 0xFFFF
    for x in b:
        c ^= x
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return c


def test_modbus_uart_with_gaps():
    """Blocks without edges are missing from this file: decoding it checks the gap filling."""
    d = load("modbus.atkdl")
    dec = d.our_decoders(sigrok=False)
    assert dec[0]["baud"] == 9600
    ann = run(d, dec)
    assert not [a for a in ann if a["kind"] == "err"]
    gap = 3.5 * 11 * d.rate / 9600
    for row in ("UART RX", "UART TX"):
        xs = data(ann, row)
        frames = [[xs[0]]]
        for p, q in zip(xs, xs[1:]):
            (frames[-1].append(q) if q["s"] - p["e"] < gap else frames.append([q]))
        assert len(frames) == 19 and all(crc16_modbus(bytes(a["val"] for a in f)) == 0 for f in frames), row


def test_i2c_eeprom():
    d = load("eeprom_24c02_i2c.atkdl")
    ann = run(d)
    assert not [a for a in ann if a["kind"] == "err"]          # read NACKs are normal
    text = "".join(chr(a["val"]) for a in data(ann) if not a["text"].startswith(("R ", "W ")) and 32 <= a["val"] < 127)
    assert "STM32 IIC TEST" in text
    assert data(ann)[0]["text"] == "W 50"


def test_spi_flash_mode3():
    d = load("spi_flash_w25q128.atkdl")
    ann = run(d, [{"type": "spi", "name": "SPI", "ch": {"clk": 0, "miso": 1, "mosi": 2, "cs": 3},
                   "cpol": 1, "cpha": 1, "fmt": "hex"}])
    mosi = [a["val"] for a in data(ann, "SPI MOSI")]
    miso = bytes(a["val"] for a in data(ann, "SPI MISO"))
    assert mosi[0] == 0x03 and b"WarShipSTM" in miso


def test_can():
    d = load("can_500K.atkdl")
    ann = run(d)
    texts = [a["text"] for a in ann]
    assert "ID 012" in texts
    assert [a["val"] for a in ann if a["kind"] == "data" and not a["text"].startswith(("ID", "DLC"))] == list(range(0x98, 0xA0))
    assert not any(a["kind"] == "err" and "CRC" in a["text"] for a in ann)


def test_ws2812():
    d = load("rgb_led_ws2812.atkdl")
    ann = run(d)
    leds = data(ann)
    assert len(leds) == 210 and sorted({a["val"] for a in leds}) == [0x004000, 0x202020, 0x400000]
    assert sum(a["text"] == "RESET" for a in ann) == 21


def test_roundtrip():
    """write_atkdl → read_atkdl gives the same edges (also across 8 Mi-sample block borders)."""
    for name in ("uart_tx_115200.atkdl", "eeprom_24c02_i2c.atkdl"):
        d = load(name)
        buf = io.BytesIO()
        K.write_atkdl(buf, d.signals, d.rate, d.enabled, trigger_sample=d.trigger_sample)
        e = K.read_atkdl(buf.getvalue())
        assert e.rate == d.rate and e.trigger_sample == d.trigger_sample
        for c in d.enabled:
            a, b = d.signals[c], e.signals[c]
            assert a.n == b.n and a.l0 == b.l0 and np.array_equal(a.e, b.e), (name, c)


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok ", k)
    print("all vendor sample tests passed")
