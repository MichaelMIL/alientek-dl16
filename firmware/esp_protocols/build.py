"""
build.py — turn scenes.py into the binary scene files the D1 mini plays, and upload them.

    python3 firmware/esp_protocols/build.py                    # writes build/scene0.bin …
    python3 firmware/esp_protocols/build.py --upload /dev/ttyUSB0

The ESP8266 has too little RAM to hold the generators and too little speed to run them between
bursts, so the PC builds every burst once and the board only plays them (player.py).

File format (little endian): records of an 8-byte header '<BBHI' (type, a, b, payload bytes;
payloads padded to 4) followed by the payload.
  W  steps: pairs of words — set mask | clear mask << 16, then the wait in ns (bits 0-28) with
     the GPIO16 operation in bits 29/30 (see proto.Wave); the board converts ns to loops.
  S  clocked stream: a = clock GPIO, b = half period in ns; payload '<HBB' (states, pins, 0),
     4 pin numbers, then one byte per clock (bit i = level of pin i).
  B  WS2812 bytes for machine.bitstream: a = GPIO, b = byte count.
  E  end of a burst (the board sends "hello world" when due and sleeps 1 ms).
"""
import argparse, os, struct, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import proto as P                                    # noqa: E402
import scenes as S                                   # noqa: E402

STORE = 8192                                         # bytes the board reserves for one scene


class Recorder(P.Wave):
    """A Wave that cuts its steps into records and turns clocked() into stream records."""

    def __init__(self):
        P.Wave.__init__(self, lambda us: int(round(us * 1000)))
        self.out = bytearray()

    def flush(self):
        if self.n:
            body = struct.pack(f"<{self.n}I", *self.buf[:self.n])
            self.out += struct.pack("<BBHI", ord("W"), 0, 0, len(body)) + body
        self.buf = P.array("I")
        self.n = 0

    def clocked(self, clk, pins, states, h):
        self.flush()
        pad = (-len(states)) % 4
        pl = list(pins) + [0] * (4 - len(pins))
        body = struct.pack("<HBB4B", len(states), len(pins), 0, *pl) + bytes(states) + bytes(pad)
        self.out += struct.pack("<BBHI", ord("S"), clk, int(round(h * 1000)), len(body)) + body

    def ws2812(self, pin, data):
        self.flush()
        body = bytes(data) + bytes((-len(data)) % 4)
        self.out += struct.pack("<BBHI", ord("B"), pin, len(data), len(body)) + body

    def end(self):
        self.flush()
        self.out += struct.pack("<BBHI", ord("E"), 0, 0, 0)


def build_scene(scene) -> bytes:
    name, idle, bursts = scene
    r = Recorder()
    for p in S.PINS:                                  # idle levels, then 2 ms to settle
        r.put(p, idle.get(p, 0))
    r.wait(2000)
    r.end()
    for _label, fn, args in bursts:
        if fn == "ws2812":
            r.ws2812(*args)
        else:
            fn(r, *args)
        r.end()
    if len(r.out) > STORE:
        raise ValueError(f"scene {name!r}: {len(r.out)} bytes, more than the board's {STORE}")
    return bytes(r.out)


def records(data: bytes):
    """(type, a, b, payload) of a scene file."""
    i = 0
    while i < len(data):
        t, a, b, n = struct.unpack_from("<BBHI", data, i)
        yield chr(t), a, b, data[i + 8:i + 8 + n]
        i += 8 + n


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=os.path.join(HERE, "build"))
    ap.add_argument("--upload", metavar="PORT", help="copy main.py, player.py and the scenes to the board")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    files = []
    for i, sc in enumerate(S.SCENES):
        data = build_scene(sc)
        fn = os.path.join(a.out, f"scene{i}.bin")
        with open(fn, "wb") as f:
            f.write(data)
        files.append(fn)
        print(f"scene{i}.bin  {len(data):5d} bytes  {sc[0]}: " + ", ".join(b[0] for b in sc[2]))
    if a.upload:
        cmd = ["mpremote", "connect", a.upload]
        for fn in [os.path.join(HERE, "player.py")] + files + [os.path.join(HERE, "main.py")]:
            cmd += ["fs", "cp", fn, ":" + os.path.basename(fn), "+"]
        cmd += ["reset"]
        subprocess.run(cmd, check=True)


if __name__ == "__main__":
    main()
