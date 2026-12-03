"""Synthetic multi-channel bus captures for the bus auto-detection tests.

Every generator returns (signals, rate, truth): 16 atk.analysis.Signal objects (unused channels
idle), the sample rate and a dict with the roles (0-based channel indices) and settings that
were used. Times inside the generators are in samples.

    sigs, rate, truth = spi(mode=3, bits=16, roles={"clk": 4, "mosi": 9, "cs": 1})
"""
from __future__ import annotations

import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from atk.analysis import Signal

NCH = 16


class Line:
    """One channel being drawn: set(t, level) appends a change (ignored if the level is the
    same); signal(n) turns it into a Signal."""

    def __init__(self, level: int = 0):
        self.l0 = self.level = int(level)
        self.t: list[int] = []

    def set(self, t, level):
        level = int(level)
        if level != self.level:
            t = int(round(t))
            if self.t and t <= self.t[-1]:          # never two changes on one sample
                t = self.t[-1] + 1
            self.t.append(t)
            self.level = level

    def signal(self, n: int) -> Signal:
        e = np.asarray([x for x in self.t if x < n], np.int64)
        return Signal(self.l0, e, n)


def assemble(lines: dict, n: int, extra: dict | None = None) -> list[Signal]:
    """lines: channel → Line; extra: channel → ready Signal (busy unrelated channels)."""
    out = [Signal(0, np.zeros(0, np.int64), n) for _ in range(NCH)]
    for c, ln in lines.items():
        out[c] = ln.signal(n)
    for c, s in (extra or {}).items():
        out[c] = s
    return out


def _roles(roles, default):
    r = dict(default)
    r.update(roles or {})
    return r


# ---------------------------------------------------------------------------
# Unrelated / negative signals
# ---------------------------------------------------------------------------

def pwm(n, rate, freq, duty=0.5, phase=0.0) -> Signal:
    """High for duty × period from phase × period on, every period."""
    per = rate / freq
    k = np.arange(int(n / per) + 2)
    t0 = phase * per + k * per
    e = np.round(np.stack((t0, t0 + duty * per), 1).ravel()).astype(np.int64)
    lv = np.tile([1, 0], len(t0))
    keep = (e > 0) & (e < n)
    e, lv = e[keep], lv[keep]
    return Signal(1 - int(lv[0]) if len(lv) else 0, e, n)


def noise(n, mean_gap, seed=1, level0=1) -> Signal:
    rng = np.random.default_rng(seed)
    gaps = rng.exponential(mean_gap, int(n / mean_gap * 1.3) + 10).astype(np.int64) + 1
    e = np.cumsum(gaps)
    return Signal(level0, e[e < n], n)


def uart_line(n, rate, baud, data: bytes, gap_bits=2.0, start=0.0, parity="none", invert=False,
              repeat=True, line: Line | None = None) -> Line:
    spb = rate / baud
    ln = line or Line(0 if invert else 1)
    idle = 0 if invert else 1
    t = start + spb * 3
    while t + spb * 12 < n:
        for b in data:
            bits = [0] + [(b >> i) & 1 for i in range(8)]
            if parity != "none":
                p = bin(b).count("1") & 1
                bits.append(p if parity == "even" else p ^ 1)
            bits.append(1)
            for k, v in enumerate(bits):
                ln.set(t + k * spb, v ^ (1 - idle))
            t += (len(bits) + gap_bits) * spb
            if t + spb * 12 >= n:
                break
        if not repeat:
            break
        t += spb * 20
    return ln


# ---------------------------------------------------------------------------
# I²C
# ---------------------------------------------------------------------------

def i2c(rate=20e6, freq=100e3, roles=None, n=None, transactions=None, nack=False, seed=3, extra=None):
    """Write/read transactions on an EEPROM-like device at 0x50. nack: the device NACKs a
    write to a second, absent address 0x3C."""
    r = _roles(roles, {"scl": 0, "sda": 1})
    P = rate / freq
    n = int(n or rate * 0.05)
    scl, sda = Line(1), Line(1)
    rng = np.random.default_rng(seed)
    t = P * 5

    def byte(v, ack):
        nonlocal t
        for k in range(9):
            bit = (v >> (7 - k)) & 1 if k < 8 else (0 if ack else 1)
            sda.set(t + P * 0.25, bit)
            scl.set(t + P * 0.5, 1)
            scl.set(t + P, 0)
            t += P

    def start():
        nonlocal t
        sda.set(t, 1)
        scl.set(t + P * 0.25, 1)
        sda.set(t + P * 0.6, 0)
        scl.set(t + P, 0)
        t += P

    def stop():
        nonlocal t
        sda.set(t + P * 0.25, 0)
        scl.set(t + P * 0.5, 1)
        sda.set(t + P, 1)
        t += P * 1.5

    tx = transactions or 0
    count = 0
    while t + P * 60 < n and (not tx or count < tx):
        start()
        if nack and count % 3 == 2:
            byte(0x3C << 1, False)
            stop()
        else:
            byte(0x50 << 1, True)
            byte(int(rng.integers(0, 256)), True)
            if count % 2:
                start()                                   # repeated start, read 3 bytes
                byte((0x50 << 1) | 1, True)
                for k in range(3):
                    byte(int(rng.integers(0, 256)), k < 2)
            else:
                for k in range(2):
                    byte(int(rng.integers(0, 256)), True)
            stop()
        count += 1
        t += P * float(rng.uniform(3, 30))
    return assemble({r["scl"]: scl, r["sda"]: sda}, n, extra), rate, \
        {"protocol": "i2c", "roles": r, "freq": freq}


# ---------------------------------------------------------------------------
# SPI / QSPI
# ---------------------------------------------------------------------------

def spi(rate=20e6, freq=1e6, mode=0, bits=8, roles=None, n=None, cs=True, miso=True, words=4,
        word_gap=2.0, cs_active_low=True, seed=4, extra=None, lsb=False):
    """Transactions of `words` words; roles keys clk, mosi, miso, cs. Without CS the
    transactions are only separated by idle clock."""
    default = {"clk": 0, "mosi": 1, "miso": 2, "cs": 3}
    r = _roles(roles, default)
    if not cs:
        r.pop("cs", None)
    if not miso:
        r.pop("miso", None)
    P = rate / freq
    n = int(n or rate * 0.05)
    cpol, cpha = mode >> 1, mode & 1
    clk, mo, mi = Line(cpol), Line(0), Line(1)
    csl = Line(1 if cs_active_low else 0)
    rng = np.random.default_rng(seed)
    dmo, dmi = 10e-9 * rate, 30e-9 * rate                 # output delays: MOSI 10 ns, MISO 30 ns
    t = P * 4
    count = 0
    while t + P * (words * (bits + word_gap) + 20) < n:
        if cs:
            csl.set(t, 0 if cs_active_low else 1)
        t += P * 1.5
        for w in range(words):
            vo = 0x03 if w == 0 else int(rng.integers(0, 1 << bits))
            vi = (1 << bits) - 1 if w == 0 else int(rng.integers(0, 1 << bits))
            for k in range(bits):
                sh = k if lsb else bits - 1 - k
                bo, bi = (vo >> sh) & 1, (vi >> sh) & 1
                if cpha == 0:
                    mo.set(t + dmo, bo)
                    mi.set(t + dmi, bi)
                    clk.set(t + P * 0.5, 1 - cpol)
                    clk.set(t + P, cpol)
                else:
                    clk.set(t, 1 - cpol)
                    mo.set(t + dmo, bo)
                    mi.set(t + dmi, bi)
                    clk.set(t + P * 0.5, cpol)
                t += P
            t += P * word_gap
        t += P
        if cs:
            csl.set(t, 1 if cs_active_low else 0)
        t += P * float(rng.uniform(10, 60))
        count += 1
    lines = {r["clk"]: clk, r["mosi"]: mo}
    if miso:
        lines[r["miso"]] = mi
    if cs:
        lines[r["cs"]] = csl
    return assemble(lines, n, extra), rate, \
        {"protocol": "spi", "roles": r, "cpol": cpol, "cpha": cpha, "bits": bits, "freq": freq}


def qspi(rate=50e6, freq=2e6, lines_n=4, roles=None, n=None, seed=8, extra=None):
    """Mode 0 quad transfers: every clock carries one nibble on IO0..IO3."""
    r = _roles(roles, {"clk": 0, "cs": 1, "io0": 2, "io1": 3, "io2": 4, "io3": 5})
    P = rate / freq
    n = int(n or rate * 0.02)
    clk, csl = Line(0), Line(1)
    io = [Line(0) for _ in range(lines_n)]
    rng = np.random.default_rng(seed)
    t = P * 4
    while t + P * 80 < n:
        csl.set(t, 0)
        t += P
        for _ in range(16):
            v = int(rng.integers(0, 256))
            for k in range(8 // lines_n):
                for j in range(lines_n):
                    io[j].set(t + 1, (v >> ((8 // lines_n - 1 - k) * lines_n + j)) & 1)
                clk.set(t + P * 0.5, 1)
                clk.set(t + P, 0)
                t += P
        t += P
        csl.set(t, 1)
        t += P * float(rng.uniform(10, 40))
    lines = {r["clk"]: clk, r["cs"]: csl}
    for j in range(lines_n):
        lines[r[f"io{j}"]] = io[j]
    return assemble(lines, n, extra), rate, {"protocol": "qspi", "roles": r, "lines": lines_n}


# ---------------------------------------------------------------------------
# I²S / TDM
# ---------------------------------------------------------------------------

def i2s(rate=20e6, fs=48000, bits=32, roles=None, n=None, tdm_slots=0, extra=None):
    """I²S (WS 50 %, changes one BCLK before the MSB) or, with tdm_slots, TDM / DSP mode with
    a one-bit frame sync before slot 0. Data changes on falling BCLK edges."""
    r = _roles(roles, {"bclk": 0, "ws": 1, "sd": 2})
    slots = tdm_slots or 2
    frame = slots * bits
    P = rate / (fs * frame)
    n = int(n or rate * 0.02)
    bclk, ws, sd = Line(0), Line(0), Line(0)
    nb = int(n / P) - 4
    amp = (1 << (bits - 2))
    dly = 20e-9 * rate                                    # SD output delay: 20 ns
    for i in range(nb):
        t = P * (i + 1)
        bclk.set(t, 0)
        pos = i % frame                                   # position of this bit in the frame
        if tdm_slots:
            ws.set(t, 1 if pos == frame - 1 else 0)       # sync pulse one bit before slot 0
        else:
            ws.set(t, 1 if pos >= bits else 0)            # right channel = WS high
        # I²S: the MSB follows one bit after the WS change
        slot, b = divmod((pos - (0 if tdm_slots else 1)) % frame, bits)
        smp = int(amp * np.sin(2 * np.pi * 1000 * (i // frame) / fs + slot)) & ((1 << bits) - 1)
        sd.set(t + dly, (smp >> (bits - 1 - b)) & 1)
        bclk.set(t + P * 0.5, 1)
    return assemble({r["bclk"]: bclk, r["ws"]: ws, r["sd"]: sd}, n, extra), rate, \
        {"protocol": "tdm" if tdm_slots else "i2s", "roles": r, "bits": bits, "fs": fs, "slots": slots}


# ---------------------------------------------------------------------------
# SWD
# ---------------------------------------------------------------------------

def _par(v, nbits):
    return bin(v & ((1 << nbits) - 1)).count("1") & 1


def swd(rate=20e6, freq=1e6, roles=None, n=None, seed=5, extra=None, reset=True):
    """Line reset, JTAG-to-SWD switch, line reset, then DP/AP reads and writes (ACK OK, some WAIT).
    SWDIO changes on falling SWCLK edges; the clock idles high between packets."""
    r = _roles(roles, {"swclk": 0, "swdio": 1})
    P = rate / freq
    n = int(n or rate * 0.02)
    clk, dio = Line(1), Line(1)
    rng = np.random.default_rng(seed)
    t = P * 4

    def bitseq(bs):
        nonlocal t
        for b in bs:
            clk.set(t, 0)
            dio.set(t + 1, b)
            clk.set(t + P * 0.5, 1)
            t += P

    def packet(apndp, rnw, addr, data, ack=(1, 0, 0)):
        a2, a3 = (addr >> 2) & 1, (addr >> 3) & 1
        req = [1, apndp, rnw, a2, a3, apndp ^ rnw ^ a2 ^ a3, 0, 1]
        bs = req + [1] + list(ack)                         # turnaround sampled as 1 (pull-up)
        if ack == (1, 0, 0):
            d = [(data >> i) & 1 for i in range(32)] + [_par(data, 32)]
            bs += (d + [1]) if rnw else ([1] + d)
        else:
            bs += [1]
        bitseq(bs + [0, 0])

    if reset:
        bitseq([1] * 56)
        bitseq([(0xE79E >> i) & 1 for i in range(16)])
        bitseq([1] * 56 + [0, 0])
    while t + P * 120 < n:
        k = int(rng.integers(0, 6))
        if k == 5:
            packet(1, 1, 0xC, 0, ack=(0, 1, 0))
        else:
            packet(int(rng.integers(0, 2)), int(rng.integers(0, 2)), int(rng.integers(0, 4)) * 4,
                   int(rng.integers(0, 1 << 32)))
        t += P * float(rng.uniform(2, 20))
    return assemble({r["swclk"]: clk, r["swdio"]: dio}, n, extra), rate, {"protocol": "swd", "roles": r}


# ---------------------------------------------------------------------------
# JTAG
# ---------------------------------------------------------------------------

# TAP states and transitions: state → (next with TMS=0, next with TMS=1)
TAP = {
    "TLR": ("RTI", "TLR"), "RTI": ("RTI", "SELDR"),
    "SELDR": ("CAPDR", "SELIR"), "CAPDR": ("SHDR", "EX1DR"), "SHDR": ("SHDR", "EX1DR"),
    "EX1DR": ("PADR", "UPDR"), "PADR": ("PADR", "EX2DR"), "EX2DR": ("SHDR", "UPDR"),
    "UPDR": ("RTI", "SELDR"),
    "SELIR": ("CAPIR", "TLR"), "CAPIR": ("SHIR", "EX1IR"), "SHIR": ("SHIR", "EX1IR"),
    "EX1IR": ("PAIR", "UPIR"), "PAIR": ("PAIR", "EX2IR"), "EX2IR": ("SHIR", "UPIR"),
    "UPIR": ("RTI", "SELDR"),
}


def jtag(rate=20e6, freq=1e6, roles=None, n=None, seed=6, extra=None, ir_len=4):
    """TAP reset, then IR scans (IDCODE / BYPASS / other) and 32-bit DR scans. TDO returns the
    IR capture value ...01 in Shift-IR and an IDCODE in Shift-DR. TMS/TDI/TDO change on falling
    TCK; the clock idles low between scans."""
    r = _roles(roles, {"tck": 0, "tms": 1, "tdi": 2, "tdo": 3})
    P = rate / freq
    n = int(n or rate * 0.02)
    tck, tms, tdi, tdo = Line(0), Line(1), Line(1), Line(1)
    rng = np.random.default_rng(seed)
    t = P * 4
    state = "TLR"
    idcode = 0x4BA00477

    def clock(m, di=1, do=None):
        nonlocal t, state
        tms.set(t + 1, m)
        tdi.set(t + 1, di)
        if do is not None:
            tdo.set(t + 2, do)
        tck.set(t + P * 0.5, 1)
        tck.set(t + P, 0)
        t += P
        state = TAP[state][m]

    def scan(ir, bits_in, out_bits):
        # from RTI: 1 (SELDR), [1 (SELIR)], 0 (CAP), 0 (SHIFT) ... last bit with TMS 1, 1 (UPD), 0 (RTI)
        clock(1)
        if ir:
            clock(1)
        clock(0)
        clock(0)
        for k, (bi, bo) in enumerate(zip(bits_in, out_bits)):
            clock(1 if k == len(bits_in) - 1 else 0, bi, bo)
        clock(1)
        clock(0)

    for _ in range(6):
        clock(1)
    clock(0)
    while t + P * 100 < n:
        instr = int(rng.integers(0, 1 << ir_len))
        cap = [1, 0] + [0] * (ir_len - 2)
        scan(True, [(instr >> i) & 1 for i in range(ir_len)], cap)
        data = int(rng.integers(0, 1 << 32))
        scan(False, [(data >> i) & 1 for i in range(32)], [(idcode >> i) & 1 for i in range(32)])
        for _ in range(int(rng.integers(1, 4))):
            clock(0)
        t += P * float(rng.uniform(5, 30))
    return assemble({r["tck"]: tck, r["tms"]: tms, r["tdi"]: tdi, r["tdo"]: tdo}, n, extra), rate, \
        {"protocol": "jtag", "roles": r}


# ---------------------------------------------------------------------------
# MDIO
# ---------------------------------------------------------------------------

def mdio(rate=20e6, freq=1e6, roles=None, n=None, seed=7, extra=None):
    """Clause-22 reads and writes: 32 × 1 preamble, ST 01, OP, PHYAD, REGAD, TA, 16 data bits.
    MDIO changes after falling MDC edges; MDC idles low between frames."""
    r = _roles(roles, {"mdc": 0, "mdio": 1})
    P = rate / freq
    n = int(n or rate * 0.02)
    mdc, md = Line(0), Line(1)
    rng = np.random.default_rng(seed)
    t = P * 4
    while t + P * 80 < n:
        read = bool(rng.integers(0, 2))
        phy, reg, val = 1, int(rng.integers(0, 32)), int(rng.integers(0, 1 << 16))
        bs = [1] * 32 + [0, 1] + ([1, 0] if read else [0, 1])
        bs += [(phy >> (4 - i)) & 1 for i in range(5)] + [(reg >> (4 - i)) & 1 for i in range(5)]
        bs += [1, 0] + [(val >> (15 - i)) & 1 for i in range(16)]
        for b in bs:
            md.set(t + 1, b)
            mdc.set(t + P * 0.5, 1)
            mdc.set(t + P, 0)
            t += P
        md.set(t + 1, 1)
        t += P * float(rng.uniform(5, 40))
    return assemble({r["mdc"]: mdc, r["mdio"]: md}, n, extra), rate, {"protocol": "mdio", "roles": r}


# ---------------------------------------------------------------------------
# PS/2
# ---------------------------------------------------------------------------

def ps2(rate=1e6, freq=12.5e3, roles=None, n=None, seed=9, extra=None, data=b"\x1c\xf0\x1c\x32\xf0\x32"):
    """Device-to-host key codes: 11 clocks per byte, data changes while CLK is high and is read
    on the falling edge."""
    r = _roles(roles, {"clk": 0, "data": 1})
    P = rate / freq
    n = int(n or rate * 0.2)
    clk, dat = Line(1), Line(1)
    rng = np.random.default_rng(seed)
    t = P * 4
    i = 0
    while t + P * 15 < n:
        b = data[i % len(data)]
        i += 1
        bits = [0] + [(b >> k) & 1 for k in range(8)] + [1 - (bin(b).count("1") & 1), 1]
        for v in bits:
            dat.set(t + P * 0.25, v)
            clk.set(t + P * 0.5, 0)
            clk.set(t + P, 1)
            t += P
        t += P * float(rng.uniform(2, 30))
    return assemble({r["clk"]: clk, r["data"]: dat}, n, extra), rate, {"protocol": "ps2", "roles": r}


# ---------------------------------------------------------------------------
# Wiegand
# ---------------------------------------------------------------------------

def wiegand26(facility, card):
    bits = [(facility >> (7 - i)) & 1 for i in range(8)] + [(card >> (15 - i)) & 1 for i in range(16)]
    even = sum(bits[:12]) & 1
    odd = 1 - (sum(bits[12:]) & 1)
    return [even] + bits + [odd]


def wiegand(rate=1e6, roles=None, n=None, pulse_us=50, interval_ms=1.0, frames=3, extra=None):
    r = _roles(roles, {"d0": 0, "d1": 1})
    n = int(n or rate * 0.5)
    d0, d1 = Line(1), Line(1)
    t = rate * 0.01
    for f in range(frames):
        for b in wiegand26(17 + f, 1000 + 37 * f):
            ln = d1 if b else d0
            ln.set(t, 0)
            ln.set(t + pulse_us * 1e-6 * rate, 1)
            t += interval_ms * 1e-3 * rate
        t += rate * 0.1
    return assemble({r["d0"]: d0, r["d1"]: d1}, n, extra), rate, {"protocol": "wiegand", "roles": r}


# ---------------------------------------------------------------------------
# UART pair
# ---------------------------------------------------------------------------

def uart_pair(rate=20e6, baud=115200, roles=None, n=None, baud2=None, extra=None, parity="none"):
    """Request on TX, answer on RX (half duplex, like Modbus); baud2: RX at another baud rate
    (two unrelated UARTs — a negative)."""
    r = _roles(roles, {"tx": 0, "rx": 1})
    n = int(n or rate * 0.1)
    spb = rate / baud
    tx = uart_line(n, rate, baud, b"AT+GMR\r\n", gap_bits=1, start=0, parity=parity)
    rx = uart_line(n, rate, baud2 or baud, b"OK 1.2.3\r\n", gap_bits=1, start=spb * 120, parity=parity)
    return assemble({r["tx"]: tx, r["rx"]: rx}, n, extra), rate, \
        {"protocol": "uart", "roles": r, "baud": baud}


# ---------------------------------------------------------------------------
# Mixing helpers
# ---------------------------------------------------------------------------

def busy_extras(n, rate, chans, seed=11) -> dict:
    """Unrelated activity for the given channels: PWM, UART, noise (cycled; repeats differ in
    frequency / baud rate / seed)."""
    out = {}
    kinds = [lambda i: pwm(n, rate, 10e3 * (i + 1), 0.3),
             lambda i: uart_line(n, rate, (9600, 38400, 2400)[i % 3], b"hello world\r\n").signal(n),
             lambda i: noise(n, rate / 50e3, seed + i),
             lambda i: pwm(n, rate, 333e3, 0.5, phase=0.37),
             lambda i: noise(n, rate / 3e3, seed + 1 + i, level0=0)]
    for i, c in enumerate(chans):
        out[c] = kinds[i % len(kinds)](i // len(kinds))
    return out


def shuffled_roles(keys, seed, avoid=()):
    rng = np.random.default_rng(seed)
    free = [c for c in range(NCH) if c not in avoid]
    pick = rng.choice(free, len(keys), replace=False)
    return {k: int(c) for k, c in zip(keys, pick)}
