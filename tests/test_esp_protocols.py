"""
test_esp_protocols.py — the D1 mini protocol firmware, checked on the PC.

Renders the scene files that firmware/esp_protocols/build.py makes for the board (the same
bytes the ESP8266 plays) into analyzer signals — 20 MS/s × 500 ms, the web app default — and runs atk.autodetect on them: each
burst must be found as its protocol.

    python3 tests/test_esp_protocols.py [-v]
"""
import os, struct, sys, time

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "firmware", "esp_protocols"))

import build                                         # noqa: E402
import scenes as S                                   # noqa: E402
from atk import analysis as A, autodetect            # noqa: E402

RATE = 20e6
N = 10_000_000                                       # 500 ms
GAP_US = 1200                                        # the board's pause between bursts

# expected protocol per scene: (protocol id, {role: pin})  — roles checked where given
EXPECT = {
    "buses": [("i2c", {"scl": S.D1, "sda": S.D2}), ("spi", {"clk": S.D5, "mosi": S.D7}),
              ("onewire", {}), ("ws2812", {}), ("uart", {})],
    "single pins": [("ir_nec", {}), ("can", {}), ("am230x", {}), ("lin", {}), ("dmx512", {}),
                    ("usb_pd", {}), ("midi", {}), ("ir_rc5", {}), ("uart", {})],
    "debug": [("swd", {"swclk": S.D1, "swdio": S.D2}), ("jtag", {"tck": S.D5, "tms": S.D8}),
              ("mdio", {"mdc": S.D3, "mdio": S.D4}), ("uart", {})],
    "audio + input": [("i2s", {"sck": S.D5}), ("ps2", {"clk": S.D1, "data": S.D2}),
                      ("wiegand", {}), ("ir_sirc", {}), ("can", {})],
    "quad + tdm": [("qspi", {"clk": S.D5}), ("tdm", {})],
}


def _steps(data):
    """(set mask, clear mask, ns) of a built scene file, as the board plays it."""
    for t, a, b, body in build.records(data):
        if t == "W":
            words = struct.unpack(f"<{len(body) // 4}I", body)
            for k in range(0, len(words), 2):
                w, d = words[k], words[k + 1]
                st, cl = w & 0xFFFF, (w >> 16) & 0xFFFF
                if d & (1 << 30):
                    if d & (1 << 29):
                        st |= 1 << 16
                    else:
                        cl |= 1 << 16
                yield st, cl, d & 0x1FFFFFFF
        elif t == "S":
            cnt, npins = struct.unpack_from("<HB", body)
            pins, states = body[4:4 + npins], body[8:8 + cnt]
            for v in states:
                st = sum(1 << pins[q] for q in range(npins) if (v >> q) & 1)
                cl = sum(1 << pins[q] for q in range(npins) if not (v >> q) & 1) | (1 << a)
                yield st, cl, b
                yield 1 << a, 0, b
            yield 0, 1 << a, 0
        elif t == "B":
            for byte in body[:b]:
                for k in range(8):
                    one = (byte >> (7 - k)) & 1
                    yield 1 << a, 0, 800 if one else 400
                    yield 0, 1 << a, 450 if one else 850
        elif t == "E":
            yield 0, 0, GAP_US * 1000


def render(scene, n=N, rate=RATE, offset_us=0.0):
    """Signals for 16 channels: the scene file played over and over (as the board does)."""
    data = build.build_scene(scene)
    steps = list(_steps(data))
    level = {p: 0 for p in S.PINS}
    l0 = dict(level)
    edges = {p: [] for p in S.PINS}
    t = -offset_us * 1000.0                          # ns; the capture starts mid-cycle
    end = n / rate * 1e9
    while t < end:
        for st, cl, ns in steps:
            for p in S.PINS:
                m = 1 << p
                v = 1 if st & m else (0 if cl & m else level[p])
                if v != level[p]:
                    level[p] = v
                    if t <= 0:
                        l0[p] = v
                    else:
                        edges[p].append(t)
            t += ns
    sigs = [A.Signal(0, np.zeros(0, np.int32), n) for _ in range(16)]
    for p in S.PINS:
        e = np.unique((np.asarray(edges[p]) * rate / 1e9).astype(np.int64))
        e = e[(e > 0) & (e < n)]
        sigs[S.CHANNEL[p] - 1] = A.Signal(l0[p], e.astype(np.int32), n)
    return sigs


def ch(pin):
    return S.CHANNEL[pin] - 1


def main():
    verbose = "-v" in sys.argv
    bad = 0
    for scene in S.SCENES:
        name = scene[0]
        for off in (0.0, 1234.5):                    # two capture phases
            sigs = render(scene, offset_us=off)
            t0 = time.time()
            r = autodetect.detect(sigs, RATE, [ch(p) for p in S.PINS])
            dt = time.time() - t0
            best = r["best"]
            got = {c["protocol"] for c in best}
            print(f"{name:14s} +{off:7.1f} µs  {dt * 1000:5.0f} ms  " +
                  ", ".join(f"{c['label']} {c['confidence']:.2f}" for c in best))
            for proto, roles in EXPECT[name]:
                hit = [c for c in best if c["protocol"] == proto]
                ok = bool(hit) and all(any(c["channels"].get(k) == ch(v) for c in hit)
                                       for k, v in roles.items())
                if not ok:
                    bad += 1
                    print(f"   MISSING {proto} {roles}  (got {sorted(got)})")
            if verbose:
                for k, v in r["channels"].items():
                    print("     ch", int(k) + 1, [(c["label"], c["confidence"]) for c in v[:2]])
                for b in r["buses"][:6]:
                    print("     bus", b["label"], b["channels"], b["confidence"])
    print("all ESP protocol scenes detected" if not bad else f"{bad} missing")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
