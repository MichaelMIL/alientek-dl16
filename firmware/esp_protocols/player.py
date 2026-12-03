# player.py — plays the scene files from build.py on the ESP8266 GPIOs with interrupts off.
#
# Steps write the GPIO set/clear registers directly (GPIO16 through its RTC register) and wait in
# a calibrated busy loop; clocked streams take one byte per clock.
import machine, micropython, struct, time
from array import array

GPIO = 0x60000300                # register base, passed in as int (constants ≥ 2**30 are objects
_O = 0.0                         # in viper); µs per step without waiting
_O16 = 0.0                       # extra µs for a step that writes GPIO16
_L = 1.0                         # wait loops per µs
_OS = 0.0                        # µs per stream clock without waiting


@micropython.viper
def _play(buf, i: int, n: int, base: int):            # words [i, n) of buf
    p = ptr32(buf)
    gs = ptr32(base + 4)                              # GPIO_OUT_W1TS
    gc = ptr32(base + 8)                              # GPIO_OUT_W1TC
    rtc = ptr32(base + 0x468)                         # RTC_GPIO_OUT (GPIO16)
    while i < n:
        w = p[i]
        d = p[i + 1]
        gs[0] = w & 0xFFFF
        gc[0] = (w >> 16) & 0xFFFF
        if (d >> 30) & 1:
            rtc[0] = (rtc[0] & (~1)) | ((d >> 29) & 1)
        k = d & 0x1FFFFFFF
        while k > 0:
            k -= 1
        i += 2


@micropython.viper
def _stream(clk: int, tab, st, n: int, h: int, base: int):
    # h = loops of the first half (data change, clock low) | loops of the second half << 16
    h1 = h & 0xFFFF
    h2 = (h >> 16) & 0xFFFF
    t = ptr32(tab)
    s = ptr8(st)
    gs = ptr32(base + 4)
    gc = ptr32(base + 8)
    rtc = ptr32(base + 0x468)
    i = 0
    while i < n:
        v = s[i] << 1
        w = t[v]
        d = t[v + 1]
        gs[0] = w & 0xFFFF
        gc[0] = ((w >> 16) & 0xFFFF) | clk            # data change with the falling clock edge
        if (d >> 30) & 1:
            rtc[0] = (rtc[0] & (~1)) | ((d >> 29) & 1)
        k = h1
        while k > 0:
            k -= 1
        gs[0] = clk                                   # rising edge: the receiver samples
        k = h2
        while k > 0:
            k -= 1
        i += 1
    gc[0] = clk


def _timed(f):
    irq = machine.disable_irq()
    t0 = time.ticks_us()
    f()
    t1 = time.ticks_us()
    machine.enable_irq(irq)
    return time.ticks_diff(t1, t0)


def calibrate(b, n=400, k=400):
    """Step overhead, GPIO16 extra and loop speed, measured in scratch buffer b (≥ 8n bytes) as
    slopes between two lengths so the call overhead drops out. GPIO16 must be low."""
    global _O, _O16, _L, _OS
    m = n // 4
    b[0:8 * n] = bytes(8 * n)
    ta = _timed(lambda: _play(b, 0, 2 * m, GPIO))
    tb = _timed(lambda: _play(b, 0, 2 * n, GPIO))
    for i in range(n):
        struct.pack_into("<I", b, 8 * i + 4, 1 << 30)      # write GPIO16 = 0
    tg = _timed(lambda: _play(b, 0, 2 * n, GPIO))
    for i in range(n):
        struct.pack_into("<I", b, 8 * i + 4, k)
    tc = _timed(lambda: _play(b, 0, 2 * n, GPIO))
    _O = (tb - ta) / (n - m)
    _O16 = (tg - tb) / n
    _L = k * n / (tc - tb)
    tab = array("I", bytearray(8))
    sa = _timed(lambda: _stream(0, tab, b, m, 0, GPIO))
    sb = _timed(lambda: _stream(0, tab, b, n, 0, GPIO))
    _OS = (sb - sa) / (n - m)
    return _O, _O16, _L, _OS


def load(fn, store):
    """Read a scene file into store and prepare it: waits in ns → loops, stream tables.
    Returns the records as tuples for run()."""
    with open(fn, "rb") as f:
        size = f.readinto(store)
    recs, i = [], 0
    mv = memoryview(store)
    while i < size:
        t, a, b, n = struct.unpack_from("<BBHI", store, i)
        p = i + 8
        if t == 87:                                   # W: steps
            for j in range(p + 4, p + n, 8):
                d = struct.unpack_from("<I", store, j)[0]
                us = (d & 0x1FFFFFFF) / 1000 - _O - (_O16 if (d >> 30) & 1 else 0)
                k = int(us * _L + 0.5)
                struct.pack_into("<I", store, j, (d & 0x60000000) | (k if k > 0 else 0))
            recs.append((87, p >> 2, (p + n) >> 2))
        elif t == 83:                                 # S: clocked stream
            cnt, npins = struct.unpack_from("<HB", store, p)
            pins = store[p + 4:p + 4 + npins]
            tab = array("I", bytearray(8 << npins))
            for v in range(1 << npins):
                s = c = 0
                for q in range(npins):
                    if (v >> q) & 1:
                        s |= 1 << pins[q]
                    else:
                        c |= 1 << pins[q]
                tab[2 * v] = (s & 0xFFFF) | ((c & 0xFFFF) << 16)
                tab[2 * v + 1] = ((1 << 30) | ((1 << 29) if s & 0x10000 else 0)) if (s | c) & 0x10000 else 0
            k2 = max(0, int((b / 1000 - _OS / 2) * _L + 0.5))
            k1 = k2 - (int(_O16 * _L + 0.5) if any(q == 16 for q in pins) else 0)   # GPIO16 costs extra
            recs.append((83, 1 << a, tab, mv[p + 8:p + 8 + cnt], max(0, k1) | (k2 << 16)))
        elif t == 66:                                 # B: WS2812 bytes
            recs.append((66, machine.Pin(a), mv[p:p + b]))
        elif t == 69:                                 # E: end of burst
            recs.append((69,))
        i = p + n
    return recs


def run(recs, store, between):
    """Play a scene once; between() is called after every burst."""
    for r in recs:
        t = r[0]
        if t == 87:
            irq = machine.disable_irq()
            _play(store, r[1], r[2], GPIO)
            machine.enable_irq(irq)
        elif t == 83:
            irq = machine.disable_irq()
            _stream(r[1], r[2], r[3], len(r[3]), r[4], GPIO)
            machine.enable_irq(irq)
        elif t == 66:
            machine.bitstream(r[1], 0, (400, 850, 800, 450), r[2])
        else:
            between()
