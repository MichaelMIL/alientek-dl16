"""Decoder tests on synthetic signals (CAN, 1-Wire, WS2812, UART/SPI/I2C) and UART on the
reference recording. Run: python3 tests/test_decoders.py  (or pytest tests/)."""
from __future__ import annotations

import glob, os, sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from atk import analysis as A  # noqa: E402
from atk.recordings import load_capture_file, load_capture_rate  # noqa: E402

RATE = 20_000_000


def signal(segs: list[tuple[int, float]], rate: float = RATE) -> A.Signal:
    """(level, duration in seconds) segments → Signal."""
    t, edges, lv = 0.0, [], segs[0][0]
    for level, dur in segs:
        if level != lv:
            edges.append(round(t * rate))
            lv = level
        t += dur
    return A.Signal(segs[0][0], np.array(edges, np.int32), round(t * rate))


def merge(*parts):
    return [s for p in parts for s in p]


# ---------------------------------------------------------------------------
# CAN
# ---------------------------------------------------------------------------

def crc15(bits: list[int]) -> int:
    """Polynomial long division of msg·x^15 by x^15+x^14+x^10+x^8+x^7+x^4+x^3+1."""
    v = int("".join(map(str, bits)), 2) << 15
    g = 0xC599
    for k in range(v.bit_length() - 1, 14, -1):
        if v >> k & 1:
            v ^= g << (k - 15)
    return v


def bits_of(v: int, n: int) -> list[int]:
    return [(v >> (n - 1 - k)) & 1 for k in range(n)]


def can_frame(ident: int, data: bytes, ext: bool = False, rtr: bool = False, dlc: int | None = None,
              bad_crc: bool = False, ack: bool = True) -> list[int]:
    dlc = len(data) if dlc is None else dlc
    if ext:
        b = [0] + bits_of(ident >> 18, 11) + [1, 1] + bits_of(ident & 0x3FFFF, 18) + [int(rtr), 0, 0]
    else:
        b = [0] + bits_of(ident, 11) + [int(rtr), 0, 0]
    b += bits_of(dlc, 4)
    if not rtr:
        for x in data:
            b += bits_of(x, 8)
    crc = crc15(b) ^ (0x0004 if bad_crc else 0)
    b += bits_of(crc, 15)
    out, run_v, n = [], None, 0
    for x in b:                                   # stuffing SOF … CRC
        out.append(x)
        n = n + 1 if x == run_v else 1
        run_v = x
        if n == 5:
            out.append(1 - x)
            run_v, n = 1 - x, 1
    return out + [1, 0 if ack else 1, 1] + [1] * 7 + [1] * 3


def can_signal(frames: list[list[int]], bitrate: float, idle_bits: int = 20) -> A.Signal:
    tb = 1 / bitrate
    segs = [(1, idle_bits * tb)]
    for f in frames:
        segs += [(x, tb) for x in f] + [(1, idle_bits * tb)]
    return signal(segs)


def data_bytes(ann, row="CAN"):
    return [a["val"] for a in ann if a["kind"] == "data" and not a["text"].startswith("ID")]


def test_can():
    frames = [can_frame(0x123, b"\x00\xff\x11\x22"),             # stuffing in data
              can_frame(0x1ABCDEF0, b"\xde\xad\xbe\xef\x00\xff\x7e\x81", ext=True),
              can_frame(0x7FF, b"", rtr=True, dlc=2),
              can_frame(0x000, b"\x00\x00"),                          # many stuff bits
              can_frame(0x05A, bytes(range(1, 9)), dlc=12)]         # DLC > 8 → 8 bytes
    for drift in (1.0, 1.01, 0.99):
        ann = A.decode_can(can_signal(frames, 500_000 * drift), RATE, 500_000)
        ids = [(a["val"], a["text"]) for a in ann if a["text"].startswith("ID")]
        assert ids == [(0x123, "ID 123"), (0x1ABCDEF0, "ID 1ABCDEF0 ext"), (0x7FF, "ID 7FF RTR"),
                       (0x000, "ID 000"), (0x05A, "ID 05A")], (drift, ids)
        assert [a["val"] for a in ann if a["text"].startswith("DLC")] == [4, 8, 2, 2, 12]
        assert data_bytes(ann) == [0x00, 0xFF, 0x11, 0x22, 0xDE, 0xAD, 0xBE, 0xEF, 0x00, 0xFF, 0x7E,
                                   0x81, 0x00, 0x00, 1, 2, 3, 4, 5, 6, 7, 8], (drift, data_bytes(ann))
        assert not [a for a in ann if a["kind"] == "err"], (drift, [a for a in ann if a["kind"] == "err"])
        assert sum(a["text"] == "ACK" for a in ann) == 5 and sum(a["text"] == "EOF" for a in ann) == 5
        crcs = [a for a in ann if a["text"].startswith("CRC")]
        assert len(crcs) == 5 and crcs[0]["val"] == crc15(
            [0] + bits_of(0x123, 11) + [0, 0, 0] + bits_of(4, 4) + sum((bits_of(x, 8) for x in b"\x00\xff\x11\x22"), []))

    # corrupted CRC, missing ACK, other bit rate / sample point
    ann = A.decode_can(can_signal([can_frame(0x321, b"\x42", bad_crc=True),
                                   can_frame(0x321, b"\x42", ack=False)], 125_000), RATE, 125_000,
                       sample_point=0.6, fmt="dec")
    errs = [a for a in ann if a["kind"] == "err"]
    assert [a.get("err") for a in errs] == ["crc", "ack"], errs
    assert [a["text"] for a in ann if a["kind"] == "data"] == ["ID 321", "66", "ID 321", "66"]

    # stuff error: 7 dominant bits inside the arbitration field
    bad = [0] + [0] * 6 + [1] * 30
    ann = A.decode_can(can_signal([bad], 500_000), RATE, 500_000)
    assert [a.get("err") for a in ann] == ["stuff"], ann

    # the run_decoders config path
    ann = A.run_decoders([can_signal(frames[:1], 500_000)], RATE,
                         [{"type": "can", "name": "BUS", "ch": {"rx": 0}, "bitrate": 500000}])
    assert ann and all(a["row"] == "BUS" for a in ann) and data_bytes(ann, "BUS") == [0, 255, 0x11, 0x22]


# ---------------------------------------------------------------------------
# 1-Wire
# ---------------------------------------------------------------------------

US = 1e-6


def ow_reset(presence=True, k=1.0):
    if presence:
        return [(0, 480 * US * k), (1, 30 * US * k), (0, 120 * US * k), (1, 330 * US * k)]
    return [(0, 480 * US * k), (1, 480 * US * k)]


def ow_bit(b, read=False, k=1.0):
    if b:
        return [(0, 6 * US * k), (1, 64 * US * k)]
    return [(0, (30 if read else 60) * US * k), (1, (40 if read else 10) * US * k)]


def ow_byte(v, read=False, k=1.0):
    return merge(*[ow_bit((v >> i) & 1, read, k) for i in range(8)])


def test_onewire():
    rom = 0x5A00000123456728
    search = merge(*[ow_bit((rom >> i) & 1, True) + ow_bit(1 - ((rom >> i) & 1), True) + ow_bit((rom >> i) & 1)
                     for i in range(64)])
    segs = merge([(1, 100 * US)], ow_reset(), ow_byte(0xCC), ow_byte(0x44),
                 ow_reset(), ow_byte(0xCC), ow_byte(0xBE), ow_byte(0x50, True), ow_byte(0x05, True),
                 ow_reset(False), ow_byte(0x33),
                 ow_reset(), ow_byte(0xF0), search,
                 ow_reset(), ow_byte(0x12), [(1, 200 * US)])
    ann = A.decode_onewire(signal(segs), RATE)
    got = [(a["text"], a.get("val"), a["kind"]) for a in ann]
    exp = [("RESET", None, "ctrl"), ("PRESENCE", None, "ctrl"), ("SKIP ROM (CC)", 0xCC, "ctrl"), ("44", 0x44, "data"),
           ("RESET", None, "ctrl"), ("PRESENCE", None, "ctrl"), ("SKIP ROM (CC)", 0xCC, "ctrl"), ("BE", 0xBE, "data"),
           ("50", 0x50, "data"), ("05", 0x05, "data"),
           ("RESET", None, "ctrl"), ("no presence", None, "err"), ("READ ROM (33)", 0x33, "ctrl"),
           ("RESET", None, "ctrl"), ("PRESENCE", None, "ctrl"), ("SEARCH ROM (F0)", 0xF0, "ctrl"),
           (f"ROM {rom:016X}", rom, "data"),
           ("RESET", None, "ctrl"), ("PRESENCE", None, "ctrl"), ("12", 0x12, "data")]
    assert got == exp, got

    # overdrive: all times / 8 (reset 60 µs, bit 0.75 / 7.5 µs)
    k = 1 / 8
    segs = merge([(1, 20 * US)], ow_reset(k=k), ow_byte(0x55, k=k), ow_byte(0xA7, k=k), [(1, 20 * US)])
    ann = A.run_decoders([signal(segs)], RATE, [{"type": "onewire", "ch": {"data": 0}, "overdrive": True}])
    assert [a["text"] for a in ann] == ["RESET", "PRESENCE", "MATCH ROM (55)", "A7"], ann
    assert all(a["row"] == "ONEWIRE" for a in ann)


# ---------------------------------------------------------------------------
# WS2812
# ---------------------------------------------------------------------------

def ws_frame(rgbs, order="GRB"):
    segs = []
    for rgb in rgbs:
        c = {"R": rgb >> 16 & 0xFF, "G": rgb >> 8 & 0xFF, "B": rgb & 0xFF, "W": 0x40}
        for ch in order:
            for i in range(7, -1, -1):
                segs += [(1, 0.8 * US), (0, 0.45 * US)] if c[ch] >> i & 1 else [(1, 0.4 * US), (0, 0.85 * US)]
    return segs


def test_ws2812():
    f1, f2 = [0xFF0000, 0x00FF00, 0x0000FF], [0x123456, 0xABCDEF, 0x000000]
    segs = merge([(0, 10 * US)], ws_frame(f1), [(0, 60 * US)], ws_frame(f2), [(0, 80 * US)])
    ann = A.decode_ws2812(signal(segs), RATE)
    leds = [a for a in ann if a["text"] != "RESET"]
    assert [a["val"] for a in leds] == f1 + f2
    assert [a["text"] for a in leds] == ["#FF0000", "#00FF00", "#0000FF", "#123456", "#ABCDEF", "#000000"]
    assert [a["idx"] for a in leds] == [0, 1, 2, 0, 1, 2]
    assert all(a["kind"] == "data" for a in leds)
    assert [a["text"] for a in ann].count("RESET") == 2
    assert ann[3]["text"] == "RESET" and ann[3]["s"] < ann[4]["s"]

    # RGBW order and a truncated frame
    segs = merge([(0, 10 * US)], ws_frame([0x102030], "RGBW"), [(0, 60 * US)],
                 ws_frame([0x010203])[:2 * 20], [(0, 60 * US)])
    ann = A.run_decoders([signal(segs)], RATE, [{"type": "ws2812", "name": "LED", "ch": {"data": 0},
                                                 "order": "RGBW"}])
    assert [(a["text"], a.get("val"), a["kind"]) for a in ann] == [
        ("#102030 W40", 0x102030, "data"), ("RESET", None, "ctrl"), ("20 bits", None, "err"), ("RESET", None, "ctrl")], ann


# ---------------------------------------------------------------------------
# existing decoders
# ---------------------------------------------------------------------------

def uart_segs(data: bytes, baud: int, parity: str = "none"):
    tb, segs = 1 / baud, [(1, 20 / baud)]
    for v in data:
        b = [(v >> i) & 1 for i in range(8)]
        if parity != "none":
            b.append((sum(b) + (parity == "odd")) % 2)
        segs += [(0, tb)] + [(x, tb) for x in b] + [(1, tb)]
    return segs + [(1, 20 / baud)]


def test_uart_spi_i2c_synthetic():
    ann = A.decode_uart(signal(uart_segs(b"Hi!\n", 115200, "even")), RATE, 115200, parity="even")
    assert [a["text"] for a in ann] == ["H", "i", "!", "\\n"] and all(a["kind"] == "data" for a in ann)
    # SPI mode 0, MSB first, 2 bytes under CS
    clk, mosi, cs, T = [(0, 2 * US)], [(0, 2 * US)], [(1, 1 * US), (0, 1 * US)], 1 * US
    for v in (0xA5, 0x3C):
        for i in range(7, -1, -1):
            clk += [(0, T / 2), (1, T / 2)]
            mosi += [((v >> i) & 1, T)]
    cs += [(0, 16 * T)] + [(1, 2 * US)]
    clk += [(0, 2 * US)]; mosi += [(0, 2 * US)]
    ann = A.decode_spi(signal(clk), signal(mosi), None, signal(cs))
    assert [a["val"] for a in ann] == [0xA5, 0x3C]
    # I2C write to 0x50: S, addr+W, data 0x0F, P
    scl, sda, T = [(1, 4 * US)], [(1, 2 * US), (0, 2 * US)], 2 * US      # START: SDA falls while SCL high
    for b in bits_of(0x50 << 1, 8) + [0] + bits_of(0x0F, 8) + [0]:
        scl += [(0, T), (1, T)]
        sda += [(b, 2 * T)]
    scl += [(0, T), (1, 4 * US)]
    sda += [(0, T + US), (1, 3 * US)]                                     # STOP: SDA rises while SCL high
    ann = A.decode_i2c(signal(scl), signal(sda))
    assert [a["text"] for a in ann] == ["S", "W 50", "0F", "P"], ann


def uart_reference() -> tuple[int, int]:
    files = sorted(glob.glob(os.path.join(ROOT, "data", "recordings", "20261128-175432", "cap_*.npz")))
    assert files, "reference recording missing"
    found = 0
    for f in files:
        _, sigs = load_capture_file(f)
        rate = load_capture_rate(f)
        assert rate == 20_000_000
        ann = A.run_decoders(sigs, rate, [{"type": "uart", "name": "UART", "ch": {"rx": 1}, "baud": 115200}])
        text = "".join(chr(a["val"]) for a in ann if a["kind"] == "data")
        found += text.count("hello world\r\n")
    return found, len(files)


def test_uart_reference_recording():
    assert uart_reference()[0] > 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("    reference recording: %d × 'hello world\\r\\n' in %d captures" % uart_reference())
    print("all decoder tests passed")
