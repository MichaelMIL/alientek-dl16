# proto.py — protocol waveform generators for the D1 mini test rig (runs on the PC).
#
# A Wave is a list of steps (pins to set, pins to clear, then wait). Each generator appends one
# burst of a protocol to a Wave and leaves the lines at their idle level. build.py turns the
# scenes into binary files that player.py on the ESP8266 plays with interrupts off;
# tests/test_esp_protocols.py renders the same files into analyzer signals for atk.autodetect.
#
# Pins are GPIO numbers (0-16). Times are microseconds.

try:
    from array import array
except ImportError:                                   # pragma: no cover
    array = None

G16 = 16


class Wave:
    """Steps packed in 2 words: [set mask (GPIO0-15) | clear mask << 16, delay | GPIO16 op].
    `conv(us)` turns a wait into the player's delay units (loops on the ESP, ns on a PC)."""

    def __init__(self, conv, buf=None):
        self.conv = conv
        self.fixed = buf is not None                  # the ESP reuses one preallocated buffer
        self.buf = buf if buf is not None else array("I")
        self.n = 0                                    # words used
        self.s = self.c = 0
        self.level = {}                               # pin → current level (for helpers)

    def reset(self):
        self.n = 0
        self.s = self.c = 0

    def put(self, pin, v):
        v = 1 if v else 0
        self.level[pin] = v
        if v:
            self.s |= 1 << pin
            self.c &= ~(1 << pin)
        else:
            self.c |= 1 << pin
            self.s &= ~(1 << pin)

    def hi(self, *pins):
        for p in pins:
            self.put(p, 1)

    def lo(self, *pins):
        for p in pins:
            self.put(p, 0)

    def wait(self, us):
        s, c = self.s, self.c
        w = (s & 0xFFFF) | ((c & 0xFFFF) << 16)
        d = self.conv(us) & 0x1FFFFFFF
        if (s | c) & 0x10000:                         # GPIO16 lives in an RTC register
            d |= 0x40000000 | ((1 << 29) if s & 0x10000 else 0)
        if self.n + 2 > len(self.buf):
            if self.fixed:
                raise MemoryError("wave buffer full")
            self.buf.append(w)
            self.buf.append(d)
        else:
            self.buf[self.n] = w
            self.buf[self.n + 1] = d
        self.n += 2
        self.s = self.c = 0

    def steps(self):
        """(set_mask, clear_mask, units) with GPIO16 as bit 16 — for the PC renderer."""
        b = self.buf
        for i in range(0, self.n, 2):
            w, d = b[i], b[i + 1]
            s, c = w & 0xFFFF, (w >> 16) & 0xFFFF
            if d & 0x40000000:
                if d & (1 << 29):
                    s |= 0x10000
                else:
                    c |= 0x10000
            yield s, c, d & 0x1FFFFFFF


# ---------------------------------------------------------------- helpers

def bits_lsb(v, n):
    return [(v >> i) & 1 for i in range(n)]


def bits_msb(v, n):
    return [(v >> (n - 1 - i)) & 1 for i in range(n)]


def parity(v):
    p = 0
    while v:
        p ^= v & 1
        v >>= 1
    return p

def clocked(w, clk, pins, states, h):
    """Continuous clock with data lines: state k (bit i = level of pins[i]) is set with the
    falling edge and held for the rising edge. The ESP player streams this from one byte per
    clock (w.clocked); the generic version writes ordinary steps."""
    if hasattr(w, "clocked"):
        return w.clocked(clk, pins, states, h)
    w.lo(clk)
    for v in states:
        for i, p in enumerate(pins):
            w.put(p, (v >> i) & 1)
        w.wait(h)
        w.hi(clk); w.wait(h); w.lo(clk)


# ---------------------------------------------------------------- single pin

def uart(w, pin, data, baud=115200, bits=8, par="N", stop=1, invert=False, gap_us=0):
    """Asynchronous serial, LSB first; idle = 1 (0 when inverted)."""
    t = 1e6 / baud
    inv = 1 if invert else 0
    for b in data:
        frame = [0] + bits_lsb(b, bits)
        if par == "E":
            frame.append(parity(b & ((1 << bits) - 1)))
        elif par == "O":
            frame.append(1 - parity(b & ((1 << bits) - 1)))
        frame += [1] * stop
        run, lvl = 0, frame[0]
        for v in frame + [None]:                      # merge equal bits into one step
            if v == lvl:
                run += 1
                continue
            w.put(pin, lvl ^ inv)
            w.wait(run * t)
            run, lvl = 1, v
        if gap_us:
            w.wait(gap_us)


def uart_break(w, pin, us, after_us, invert=False):
    w.put(pin, 1 if invert else 0)
    w.wait(us)
    w.put(pin, 0 if invert else 1)
    w.wait(after_us)


def lin(w, pin, ident, data, baud=19200):
    """LIN 2.x frame: break, sync 0x55, protected id, data, enhanced checksum."""
    t = 1e6 / baud
    i = ident & 0x3F
    p0 = (i ^ (i >> 1) ^ (i >> 2) ^ (i >> 4)) & 1
    p1 = 1 - ((i >> 1) ^ (i >> 3) ^ (i >> 4) ^ (i >> 5)) & 1
    pid = i | (p0 << 6) | (p1 << 7)
    s = pid
    for b in data:
        s += b
        if s > 0xFF:
            s -= 0xFF
    uart_break(w, pin, 13 * t, 1 * t)
    uart(w, pin, [0x55, pid] + list(data) + [(~s) & 0xFF], baud, gap_us=t)


def dmx512(w, pin, slots):
    """DMX512: break ≥ 88 µs, mark-after-break, start code 0 + slots at 250 kbaud 8N2."""
    uart_break(w, pin, 120, 16)
    uart(w, pin, [0] + list(slots), 250000, stop=2)


def midi(w, pin, note=60, vel=100):
    uart(w, pin, [0x90, note, vel], 31250, gap_us=200)
    uart(w, pin, [0x80, note, 0], 31250)


def can_crc15(bits):
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= 0x4599
    return crc


def can(w, pin, ident, data, bitrate=125000):
    """Classic CAN data frame (11-bit id), bit-stuffed, CRC-15, ACK driven dominant; idle 1."""
    t = 1e6 / bitrate
    f = [0] + bits_msb(ident, 11) + [0, 0, 0] + bits_msb(len(data), 4)
    for b in data:
        f += bits_msb(b, 8)
    f += bits_msb(can_crc15(f), 15)
    out, run, last = [], 0, None
    for b in f:                                       # stuffing: after 5 equal bits a complement
        out.append(b)
        run = run + 1 if b == last else 1
        last = b
        if run == 5:
            out.append(1 - b)
            last, run = 1 - b, 1
    out += [1, 0, 1] + [1] * 7                        # CRC delimiter, ACK, ACK delim, EOF
    run, lvl = 0, out[0]
    for v in out + [None]:
        if v == lvl:
            run += 1
            continue
        w.put(pin, lvl)
        w.wait(run * t)
        run, lvl = 1, v
    w.wait(3 * t)                                     # intermission


def crc8_maxim(data):
    crc = 0
    for b in data:
        for _ in range(8):
            mix = (crc ^ b) & 1
            crc >>= 1
            if mix:
                crc ^= 0x8C
            b >>= 1
    return crc


def onewire(w, pin):
    """DS18B20 conversation: reset/presence, Skip ROM + Convert T; reset, Skip ROM + Read
    Scratchpad, 9 bytes back (the sensor's read slots)."""
    def reset():
        w.lo(pin); w.wait(480)
        w.hi(pin); w.wait(70)
        w.lo(pin); w.wait(120)                        # presence pulse
        w.hi(pin); w.wait(290)

    def slot(bit):
        if bit:
            w.lo(pin); w.wait(6); w.hi(pin); w.wait(64)
        else:
            w.lo(pin); w.wait(60); w.hi(pin); w.wait(10)

    def byte(b):
        for i in range(8):
            slot((b >> i) & 1)

    reset(); byte(0xCC); byte(0x44)
    w.wait(200)
    reset(); byte(0xCC); byte(0xBE)
    sp = [0x91, 0x01, 0x4B, 0x46, 0x7F, 0xFF, 0x0F, 0x10]       # 25.06 °C
    for b in sp + [crc8_maxim(sp)]:
        byte(b)


def ws2812(w, pin, grb):
    """PC rendering of WS2812 bits (the ESP sends them with machine.bitstream)."""
    for b in grb:
        for v in bits_msb(b, 8):
            w.hi(pin); w.wait(0.8 if v else 0.4)
            w.lo(pin); w.wait(0.45 if v else 0.85)
    w.wait(80)


def ir_nec(w, pin, addr, cmd, repeat=True):
    """Demodulated IR receiver output (active low): 9 ms + 4.5 ms header, 32 bits, stop."""
    def mark(us):
        w.lo(pin); w.wait(us)

    def space(us):
        w.hi(pin); w.wait(us)

    mark(9000); space(4500)
    for b in (addr, (~addr) & 0xFF, cmd, (~cmd) & 0xFF):
        for v in bits_lsb(b, 8):
            mark(562); space(1687 if v else 562)
    mark(562); space(40000 if repeat else 2000)
    if repeat:
        mark(9000); space(2250); mark(562); space(1000)


def ir_rc5(w, pin, addr, cmd, toggle=0):
    """RC5 at the receiver output (active low): 889 µs Manchester, '1' = high then low."""
    half = 889
    bits = [1, 1, toggle] + bits_msb(addr, 5) + bits_msb(cmd, 6)
    for v in bits:
        if v:
            w.hi(pin); w.wait(half); w.lo(pin); w.wait(half)
        else:
            w.lo(pin); w.wait(half); w.hi(pin); w.wait(half)
    w.hi(pin); w.wait(5000)


def ir_sirc(w, pin, addr, cmd, frames=2):
    """Sony SIRC 12 bit (active low): 2.4 ms header, 600 µs units, 45 ms frame period."""
    for _ in range(frames):
        total = 2400 + 600
        w.lo(pin); w.wait(2400); w.hi(pin); w.wait(600)
        for v in bits_lsb(cmd, 7) + bits_lsb(addr, 5):
            m = 1200 if v else 600
            w.lo(pin); w.wait(m); w.hi(pin); w.wait(600)
            total += m + 600
        w.wait(max(1000, 45000 - total))


def dht11(w, pin, hum=55, temp=24):
    """Host start (18 ms low), sensor response 80/80 µs, 40 bits (50 µs low + 26/70 µs high)."""
    data = [hum, 0, temp, 0]
    data.append(sum(data) & 0xFF)
    w.lo(pin); w.wait(18000)
    w.hi(pin); w.wait(30)
    w.lo(pin); w.wait(80)
    w.hi(pin); w.wait(80)
    for b in data:
        for v in bits_msb(b, 8):
            w.lo(pin); w.wait(50)
            w.hi(pin); w.wait(70 if v else 26)
    w.lo(pin); w.wait(50)
    w.hi(pin); w.wait(1000)


_4B5B = [0b11110, 0b01001, 0b10100, 0b10101, 0b01010, 0b01011, 0b01110, 0b01111,
         0b10010, 0b10011, 0b10110, 0b10111, 0b11010, 0b11011, 0b11100, 0b11101]
_SYNC1, _SYNC2, _EOP = 0b11000, 0b10001, 0b01101


def _crc32(data):
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


def usb_pd(w, pin, msg_id=0, kind=1):
    """USB PD control message (GoodCRC = 1, Accept = 3 …) on CC: BMC at 300 kbit/s,
    preamble, SOP, header, CRC-32, EOP."""
    half = 1e6 / 300000 / 2
    head = kind | (1 << 6) | (msg_id & 7) << 9        # spec rev 2.0, no data objects
    raw = [0, 1] * 32                                  # preamble
    syms = [_SYNC1, _SYNC1, _SYNC1, _SYNC2]
    payload = [head & 0xFF, head >> 8]
    crc = _crc32(payload)
    for b in payload + [crc & 0xFF, (crc >> 8) & 0xFF, (crc >> 16) & 0xFF, crc >> 24]:
        syms += [_4B5B[b & 15], _4B5B[b >> 4]]
    syms.append(_EOP)
    for s in syms:
        raw += bits_lsb(s, 5)
    lvl = 0
    w.lo(pin); w.wait(20)
    for v in raw:                                      # BMC: toggle at every bit, again mid-bit for 1
        lvl ^= 1
        w.put(pin, lvl)
        if v:
            w.wait(half)
            lvl ^= 1
            w.put(pin, lvl)
        w.wait(half if v else 2 * half)
    if lvl:                                            # end low (hold after the last edge)
        lvl = 0
        w.put(pin, 0)
        w.wait(2 * half)
    w.wait(50)


# ---------------------------------------------------------------- buses (clocked)

def i2c(w, scl, sda, addr=0x50, reg=0x00, data=(0x48, 0x69, 0x21), khz=100):
    """EEPROM-style: write the register address, repeated start, read len(data) bytes."""
    q = 250.0 / khz                                    # quarter period

    def start():
        w.hi(sda); w.wait(q); w.hi(scl); w.wait(q)
        w.lo(sda); w.wait(2 * q); w.lo(scl); w.wait(q)

    def stop():
        w.lo(sda); w.wait(q); w.hi(scl); w.wait(q); w.hi(sda); w.wait(4 * q)

    def bit(v):
        w.put(sda, v); w.wait(q)
        w.hi(scl); w.wait(2 * q)
        w.lo(scl); w.wait(q)

    def byte(b, ack):
        for v in bits_msb(b, 8):
            bit(v)
        bit(0 if ack else 1)

    start(); byte(addr << 1, 1); byte(reg, 1)
    start(); byte((addr << 1) | 1, 1)
    for i, b in enumerate(data):
        byte(b, i < len(data) - 1)                     # master NACKs the last byte
    stop()


def spi(w, clk, mosi, miso, cs, tx, rx, mode=0, khz=500):
    """One CS-framed transfer, MSB first."""
    h = 500.0 / khz
    cpol, cpha = mode >> 1, mode & 1
    w.put(clk, cpol); w.lo(cs); w.wait(h)
    for a, b in zip(tx, rx):
        for i in range(8):
            va, vb = (a >> (7 - i)) & 1, (b >> (7 - i)) & 1
            if cpha:
                w.put(clk, 1 - cpol)                   # leading edge: data change
                w.put(mosi, va); w.put(miso, vb); w.wait(h)
                w.put(clk, cpol); w.wait(h)            # trailing edge: sample
            else:
                w.put(mosi, va); w.put(miso, vb); w.wait(h)
                w.put(clk, 1 - cpol); w.wait(h)        # leading edge: sample
                w.put(clk, cpol)
        w.wait(h)
    w.wait(h); w.hi(cs); w.wait(4 * h)


def qspi(w, clk, cs, ios, data, khz=500):
    """Quad output: command 0xEB on IO0 (1 bit per clock), then nibbles on IO0-3, mode 0."""
    h = 500.0 / khz
    w.lo(clk); w.lo(cs); w.wait(h)
    for v in bits_msb(0xEB, 8):
        w.put(ios[0], v); w.wait(h); w.hi(clk); w.wait(h); w.lo(clk)
    for b in data:
        for nib in (b >> 4, b & 15):
            for k in range(4):
                w.put(ios[k], (nib >> k) & 1)
            w.wait(h); w.hi(clk); w.wait(h); w.lo(clk)
    w.wait(h); w.hi(cs)
    for p in ios:
        w.lo(p)
    w.wait(4 * h)



def swd(w, swclk, swdio, khz=500):
    """Line reset, JTAG-to-SWD, line reset, then six DP/AP transfers (clocked stream)."""
    st = bytearray()

    def clk(v):
        st.append(v)

    def req(ap, rnw, a):
        a2, a3 = a & 1, (a >> 1) & 1
        for v in (1, ap, rnw, a2, a3, ap ^ rnw ^ a2 ^ a3, 0, 1):
            clk(v)

    def word(v):
        for b in bits_lsb(v, 32) + [parity(v)]:
            clk(b)

    def ack_ok():
        for b in (1, 0, 0):
            clk(b)

    def read(ap, a, v):
        req(ap, 1, a); clk(1); ack_ok(); word(v); clk(1); clk(0); clk(0)

    def write(ap, a, v):
        req(ap, 0, a); clk(1); ack_ok(); clk(1); word(v); clk(0); clk(0)

    for b in [1] * 56 + bits_lsb(0xE79E, 16) + [1] * 56 + [0] * 4:
        clk(b)
    read(0, 0, 0x2BA01477)                            # DP IDCODE
    write(0, 1, 0x50000000)                           # DP CTRL/STAT: power-up requests
    read(0, 1, 0xF0000040)                            # DP CTRL/STAT: acknowledged
    write(0, 2, 0x000000F0)                           # DP SELECT: AP 0, bank 15
    read(1, 3, 0x24770011)                            # AP IDR (posted)
    read(0, 3, 0x24770011)                            # DP RDBUFF
    for _ in range(6):
        clk(0)
    h = 500.0 / khz
    clocked(w, swclk, (swdio,), st, h)
    w.wait(4 * h)


def jtag(w, tck, tms, tdi, tdo, khz=500):
    """TAP reset, shift IR = IDCODE (4 bit), shift DR: 32-bit IDCODE out on TDO (clocked stream)."""
    st = bytearray()

    def clk(m, di=0, do=0):
        st.append(m | (di << 1) | (do << 2))

    for _ in range(6):
        clk(1)                                        # Test-Logic-Reset
    clk(0)                                            # Run-Test/Idle
    for m in (1, 1, 0, 0):
        clk(m)                                        # Select-DR, Select-IR, Capture-IR, Shift-IR
    ir, cap = 0b1110, 0b0001
    for i in range(4):
        clk(1 if i == 3 else 0, (ir >> i) & 1, (cap >> i) & 1)
    clk(1); clk(0)                                    # Update-IR, Idle
    for m in (1, 0, 0):
        clk(m)                                        # Select-DR, Capture-DR, Shift-DR
    idc = 0x4BA00477
    for i in range(32):
        clk(1 if i == 31 else 0, 0, (idc >> i) & 1)
    clk(1); clk(0); clk(0)                            # Update-DR, Idle
    h = 500.0 / khz
    clocked(w, tck, (tms, tdi, tdo), st, h)
    w.lo(tms, tdi, tdo); w.wait(4 * h)


def mdio(w, mdc, md, phy=1, khz=500):
    """Clause 22: read register 2 (PHY id 0x0141), write register 0 (0x1140) (clocked stream)."""
    st = bytearray()
    for op, reg, val in (("r", 2, 0x0141), ("w", 0, 0x1140)):
        bits = [1] * 32 + [0, 1] + ([1, 0] if op == "r" else [0, 1])
        bits += bits_msb(phy, 5) + bits_msb(reg, 5) + [1, 0] + bits_msb(val, 16) + [1, 1]
        st.extend(bytes(bits))
    h = 500.0 / khz
    clocked(w, mdc, (md,), st, h)
    w.hi(md); w.wait(4 * h)


def ps2(w, clk, data, codes=(0x1C, 0xF0, 0x1C)):
    """Device → host, 12.5 kHz: data changes while CLK is high, read on the falling edge."""
    for b in codes:
        bits = [0] + bits_lsb(b, 8) + [1 - parity(b), 1]
        for v in bits:
            w.put(data, v); w.wait(20)
            w.lo(clk); w.wait(40)
            w.hi(clk); w.wait(20)
        w.hi(data); w.wait(800)


def wiegand(w, d0, d1, facility=123, card=4567):
    """Wiegand 26: 50 µs low pulses on D0 (0) or D1 (1), 1 ms apart; idle high."""
    v = (facility << 16) | card
    body = bits_msb(v, 24)
    bits = [parity(v >> 12)] + body + [1 - parity(v & 0xFFF)]
    w.hi(d0, d1)
    for b in bits:
        p = d1 if b else d0
        w.lo(p); w.wait(50); w.hi(p); w.wait(950)
    w.wait(2000)


def i2s_states(frames=40, bits=16):
    """(WS, SD) per clock for 16-bit stereo I²S: WS changes one clock before the MSB."""
    n = frames * 2 * bits
    out = bytearray(n)
    i = 0
    for f in range(frames):
        x = (f * 2731) & 0x7FFF                        # a slow ramp, left; inverted right
        for side, v in ((0, x), (1, (~x) & 0xFFFF)):
            for k in range(bits):
                ws = side if k < bits - 1 else 1 - side   # next clock's WS
                out[i] = ws | (((v >> (bits - 1 - k)) & 1) << 1)
                i += 1
    out[n - 1] &= 2                                    # after the last word WS returns to 0
    return out


def i2s(w, bck, ws, sd, frames=40, khz=1000):
    """I²S, 16-bit stereo, continuous bit clock for `frames` frames."""
    clocked(w, bck, (ws, sd), i2s_states(frames), 500.0 / khz)
    w.lo(ws, sd); w.wait(4 * 500.0 / khz)


def tdm_states(frames=24, slots=4, bits=16):
    """(frame sync, data) per clock: one-clock sync pulse with the MSB of slot 0."""
    out = bytearray(frames * slots * bits)
    i = 0
    for f in range(frames):
        for s in range(slots):
            v = (0x1111 * (s + 1) + f * 0x0101) & 0xFFFF
            for k, b in enumerate(bits_msb(v, bits)):
                out[i] = (1 if (s == 0 and k == 0) else 0) | (b << 1)
                i += 1
    return out


def tdm(w, clk, frame, data, frames=24, khz=1000):
    clocked(w, clk, (frame, data), tdm_states(frames), 500.0 / khz)
    w.lo(frame, data); w.wait(4 * 500.0 / khz)
