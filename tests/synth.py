"""Synthetic test signals: a pulse-list builder and generators for the single-pin protocols
(UART, LIN, DMX512, MIDI, CAN, 1-Wire, WS2812, IR NEC / RC5 / SIRC, AM230x / DHT11, USB PD,
Manchester, PWM / clock / servo, noise). Every generator returns an atk.analysis.Signal.

    from tests import synth as S          (or `import synth` from inside tests/)
    sig = S.uart(b"hello", 115200, rate=20e6)
"""
from __future__ import annotations

import os, sys, zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from atk.analysis import Signal, can_crc15


class Builder:
    """Accumulates (level, duration in s) pieces; edges are rounded to samples from the exact
    running time, so long sequences don't drift."""

    def __init__(self, rate: float, level: int = 1, lead: float = 0.0):
        self.rate, self.t, self.l0 = float(rate), 0.0, int(level)
        self.edges, self.level = [], int(level)
        if lead:
            self.add(level, lead)

    def add(self, level: int, dur: float) -> "Builder":
        level = int(level)
        if level != self.level:
            self.edges.append(int(round(self.t * self.rate)))
            self.level = level
        self.t += dur
        return self

    def pulses(self, pulses) -> "Builder":
        for lv, d in pulses:
            self.add(lv, d)
        return self

    def bits(self, bits, bit_s: float) -> "Builder":
        for b in bits:
            self.add(b, bit_s)
        return self

    def signal(self, tail: float = 0.0) -> Signal:
        n = int(round((self.t + tail) * self.rate)) + 1
        l0 = self.l0 ^ (sum(x <= 0 for x in self.edges) & 1)          # a change at sample 0 sets l0
        e = np.asarray([x for x in self.edges if 0 < x < n], np.int64)
        e = e[np.concatenate(([True], np.diff(e) > 0))] if len(e) else e     # drop zero-width pulses
        return Signal(l0, e.astype(np.int32), n)


def from_pulses(pulses, rate: float, tail: float = 0.0) -> Signal:
    """Signal from [(level, seconds), …]; it starts at the first piece's level."""
    pulses = list(pulses)
    return Builder(rate, pulses[0][0] if pulses else 0).pulses(pulses).signal(tail)


def from_bits(bits, bit_s: float, rate: float, idle: int = 1, lead: float = 0.0, tail: float = 0.0) -> Signal:
    return Builder(rate, idle, lead).bits(bits, bit_s).signal(tail)


def concat(*sigs: Signal) -> Signal:
    """Signals one after another (levels are joined, the next one's l0 continues)."""
    e, off, lv = [], 0, sigs[0].l0
    for s in sigs:
        if s.l0 != lv:
            e.append(np.array([off]))
        e.append(s.e.astype(np.int64) + off)
        lv = s.l0 ^ (len(s.e) & 1)
        off += s.n
    e = np.concatenate(e) if e else np.zeros(0, np.int64)
    return Signal(sigs[0].l0, e[e > 0].astype(np.int32), off)


# ---------------------------------------------------------------------------
# UART family
# ---------------------------------------------------------------------------

def uart_bits(v: int, data_bits: int = 8, parity: str = "none", stop_bits: int = 1) -> list[int]:
    """Logical bits of one frame (1 = mark/idle): start, data LSB first, parity, stop."""
    d = [(v >> i) & 1 for i in range(data_bits)]
    p = [] if parity == "none" else [(sum(d) & 1) ^ (parity == "odd")]
    return [0] + d + p + [1] * stop_bits


def uart(data, baud: float, rate: float = 20e6, data_bits: int = 8, parity: str = "none",
         stop_bits: int = 1, invert: bool = False, gap_bits=0.0, lead: float = 1e-3,
         tail: float = 1e-3, seed: int = 1, builder: Builder | None = None) -> Signal | Builder:
    """Frames for every value in `data`. gap_bits: idle bits between frames (number, or
    (lo, hi) for random gaps). With `builder`, appends to it and returns it."""
    bit = 1 / baud
    rng = np.random.default_rng(seed)
    b = builder or Builder(rate, 0 if invert else 1, lead)
    for v in data:
        for x in uart_bits(int(v), data_bits, parity, stop_bits):
            b.add(x ^ invert, bit)
        g = rng.uniform(*gap_bits) if isinstance(gap_bits, tuple) else gap_bits
        if g:
            b.add(1 ^ invert, g * bit)
    return b if builder else b.signal(tail)


def lin_pid(i: int) -> int:
    bit = lambda k: (i >> k) & 1
    return (i & 0x3F) | (bit(0) ^ bit(1) ^ bit(2) ^ bit(4)) << 6 | (1 ^ bit(1) ^ bit(3) ^ bit(4) ^ bit(5)) << 7


def lin_checksum(bs) -> int:
    s = 0
    for b in bs:
        s += b
        if s > 255:
            s -= 255
    return (~s) & 0xFF


def lin(frames, baud: float = 19200, rate: float = 2e6, version: int = 2, gap: float = 5e-3) -> Signal:
    """frames: [(id, data bytes or None for header only), …]: break (13 bits) + delimiter,
    0x55, PID, data, checksum (classic for version 1, enhanced for 2)."""
    bit = 1 / baud
    b = Builder(rate, 1, 2e-3)
    for fid, data in frames:
        b.add(0, 13 * bit).add(1, 1 * bit)
        pid = lin_pid(fid)
        out = [0x55, pid]
        if data is not None:
            out += list(data) + [lin_checksum(([pid] if version == 2 else []) + list(data))]
        uart(out, baud, rate, gap_bits=0.5, builder=b)
        b.add(1, gap)
    return b.signal(1e-3)


def dmx512(packets, rate: float = 4e6, break_us: float = 120, mab_us: float = 12,
           mbb_us: float = 20) -> Signal:
    """packets: [[start code, slot1, …], …] at 250 kbaud 8N2; mbb_us = mark before break
    (sigrok's dmx512 takes any idle run > 88 µs for a break, so keep it short)."""
    b = Builder(rate, 1, mbb_us * 1e-6)
    for p in packets:
        b.add(0, break_us * 1e-6).add(1, mab_us * 1e-6)
        uart(p, 250000, rate, stop_bits=2, builder=b)
        b.add(1, mbb_us * 1e-6)
    return b.signal(mbb_us * 1e-6)


def midi(msgs, rate: float = 1e6, gap: float = 2e-3) -> Signal:
    b = Builder(rate, 1, 1e-3)
    for m in msgs:
        uart(m, 31250, rate, builder=b)
        b.add(1, gap)
    return b.signal(1e-3)


# ---------------------------------------------------------------------------
# CAN
# ---------------------------------------------------------------------------

def can_frame_bits(ident: int, data: bytes = b"", ext: bool = False, rtr: bool = False) -> list[int]:
    """Wire bits of one frame incl. stuffing, CRC, ACK (dominant), EOF and intermission."""
    bits = lambda v, n: [(v >> (n - 1 - i)) & 1 for i in range(n)]
    dlc = len(data)
    if ext:
        f = [0] + bits(ident >> 18, 11) + [1, 1] + bits(ident & 0x3FFFF, 18) + [int(rtr), 0, 0] + bits(dlc, 4)
    else:
        f = [0] + bits(ident, 11) + [int(rtr), 0, 0] + bits(dlc, 4)
    if not rtr:
        for x in data:
            f += bits(x, 8)
    f += bits(can_crc15(f), 15)
    out, run_v, run_n = [], -1, 0
    for b in f:
        out.append(b)
        run_n, run_v = (run_n + 1 if b == run_v else 1), b
        if run_n == 5:
            out.append(1 - b)
            run_v, run_n = 1 - b, 1
    return out + [1, 0, 1] + [1] * 7 + [1] * 3


def can(frames, bitrate: float = 500e3, rate: float = 20e6, gap_bits: int = 20) -> Signal:
    """frames: [(id, data bytes, ext), …]."""
    b = Builder(rate, 1, 30 / bitrate)
    for fr in frames:
        ident, data = fr[0], bytes(fr[1])
        b.bits(can_frame_bits(ident, data, fr[2] if len(fr) > 2 else ident > 0x7FF), 1 / bitrate)
        b.add(1, gap_bits / bitrate)
    return b.signal(20 / bitrate)


# ---------------------------------------------------------------------------
# 1-Wire, WS2812
# ---------------------------------------------------------------------------

def onewire(transactions, rate: float = 2e6, overdrive: bool = False) -> Signal:
    """transactions: [[byte, …], …], each after a reset + presence."""
    k = 1 / 8 if overdrive else 1
    us = 1e-6 * k
    b = Builder(rate, 1, 100e-6)
    for tr in transactions:
        b.add(0, 500 * us).add(1, 40 * us).add(0, 120 * us).add(1, 360 * us)
        for v in tr:
            for i in range(8):
                if (v >> i) & 1:
                    b.add(0, 6 * us).add(1, 64 * us)
                else:
                    b.add(0, 62 * us).add(1, 8 * us)
        b.add(1, 1e-3)
    return b.signal(200e-6)


def ws2812(frames, rate: float = 20e6, order: str = "GRB", t0h: float = 0.4, t1h: float = 0.8,
           period: float = 1.25, reset_us: float = 80) -> Signal:
    """frames: [[0xRRGGBB, …], …] (RGBW: 0xWWRRGGBB with order "GRBW")."""
    b = Builder(rate, 0, 50e-6)
    for leds in frames:
        for c in leds:
            ch = {"R": (c >> 16) & 0xFF, "G": (c >> 8) & 0xFF, "B": c & 0xFF, "W": (c >> 24) & 0xFF}
            for col in order:
                for i in range(7, -1, -1):
                    h = t1h if (ch[col] >> i) & 1 else t0h
                    b.add(1, h * 1e-6).add(0, (period - h) * 1e-6)
        b.add(0, reset_us * 1e-6)
    return b.signal(10e-6)


# ---------------------------------------------------------------------------
# Infrared (receiver output: active-low by default)
# ---------------------------------------------------------------------------

def _ir(rate, active_high):
    idle = 0 if active_high else 1
    return Builder(rate, idle, 5e-3), 1 - idle, idle


def ir_nec(cmds, rate: float = 1e6, repeats: int = 1, active_high: bool = False) -> Signal:
    """cmds: [(address, command), …]; each followed by `repeats` repeat codes."""
    b, A, I = _ir(rate, active_high)
    for adr, cmd in cmds:
        v = adr | ((adr ^ 0xFF) << 8) if adr < 256 else adr
        v |= cmd << 16 | (cmd ^ 0xFF) << 24
        b.add(A, 9e-3).add(I, 4.5e-3)
        for i in range(32):
            b.add(A, 562.5e-6).add(I, 1687.5e-6 if (v >> i) & 1 else 562.5e-6)
        b.add(A, 562.5e-6).add(I, 40e-3)
        for _ in range(repeats):
            b.add(A, 9e-3).add(I, 2.25e-3).add(A, 562.5e-6).add(I, 96e-3)
    return b.signal(10e-3)


def ir_rc5(cmds, rate: float = 1e6, active_high: bool = False) -> Signal:
    """cmds: [(address 0–31, command 0–127, toggle), …]; Manchester, 889 µs half bits,
    1 = space then mark."""
    b, A, I = _ir(rate, active_high)
    h = 889e-6
    for adr, cmd, tog in cmds:
        bits = [1, 0 if cmd >= 64 else 1, tog] + [(adr >> (4 - i)) & 1 for i in range(5)] \
            + [(cmd >> (5 - i)) & 1 for i in range(6)]
        for x in bits:
            b.add(I if x else A, h).add(A if x else I, h)
        b.add(I, 114e-3 - 28 * h)
    return b.signal(10e-3)


def ir_sirc(cmds, rate: float = 1e6, nbits: int = 12, active_high: bool = False) -> Signal:
    """cmds: [(command 0–127, address), …], each sent 3 times (45 ms frame period)."""
    b, A, I = _ir(rate, active_high)
    for cmd, adr in cmds:
        v = cmd | adr << 7
        for _ in range(3):
            b.add(A, 2.4e-3)
            dur = 2.4e-3
            for i in range(nbits):
                m = 1.2e-3 if (v >> i) & 1 else 0.6e-3
                b.add(I, 0.6e-3).add(A, m)
                dur += 0.6e-3 + m
            b.add(I, 45e-3 - dur)
    return b.signal(10e-3)


# ---------------------------------------------------------------------------
# AM230x / DHT11
# ---------------------------------------------------------------------------

def am230x(readings, rate: float = 1e6, dht11: bool = False, interval: float = 0.1) -> Signal:
    """readings: [(humidity %, temperature °C), …]."""
    b = Builder(rate, 1, 1e-3)
    for hum, temp in readings:
        if dht11:
            v = [int(hum), int(round(hum * 10)) % 10, int(temp), int(round(temp * 10)) % 10]
        else:
            h, t = int(round(hum * 10)), int(round(abs(temp) * 10))
            v = [h >> 8, h & 0xFF, (t >> 8) | (0x80 if temp < 0 else 0), t & 0xFF]
        v.append(sum(v) & 0xFF)
        b.add(0, 18e-3 if dht11 else 1e-3).add(1, 30e-6).add(0, 80e-6).add(1, 80e-6)
        for x in v:
            for i in range(7, -1, -1):
                b.add(0, 50e-6).add(1, 70e-6 if (x >> i) & 1 else 26e-6)
        b.add(0, 50e-6).add(1, interval)
    return b.signal(1e-3)


# ---------------------------------------------------------------------------
# USB PD (BMC), Manchester
# ---------------------------------------------------------------------------

_4B5B = [0b11110, 0b01001, 0b10100, 0b10101, 0b01010, 0b01011, 0b01110, 0b01111,
         0b10010, 0b10011, 0b10110, 0b10111, 0b11010, 0b11011, 0b11100, 0b11101]
_S1, _S2, _EOP = 0b11000, 0b10001, 0b01101


def bmc(bits, bitrate: float, rate: float, level: int = 0, builder: Builder | None = None):
    """Biphase mark: a transition at every bit start, another one mid-bit for a 1."""
    b = builder or Builder(rate, level, 20e-6)
    ui = 1 / bitrate
    lv = b.level
    for x in bits:
        lv ^= 1
        if x:
            b.add(lv, ui / 2)
            lv ^= 1
            b.add(lv, ui / 2)
        else:
            b.add(lv, ui)
    return b


def usb_pd(messages, rate: float = 10e6, bitrate: float = 300e3, gap: float = 200e-6) -> Signal:
    """messages: [(header 16 bit, [data words]), …] → preamble, SOP, 4b5b payload, CRC32, EOP.
    The number of data objects in the header (bits 12–14) is set from the word count."""
    b = Builder(rate, 0, 50e-6)
    for head, words in messages:
        head = (head & ~0x7000) | (len(words) << 12)
        payload = head.to_bytes(2, "little") + b"".join(w.to_bytes(4, "little") for w in words)
        payload += zlib.crc32(payload).to_bytes(4, "little")
        syms = [_S1, _S1, _S1, _S2]
        for x in payload:
            syms += [_4B5B[x & 0xF], _4B5B[x >> 4]]
        syms.append(_EOP)
        bits = [i & 1 for i in range(64)]
        for s in syms:
            bits += [(s >> i) & 1 for i in range(5)]
        bmc(bits, bitrate, rate, builder=b)
        b.add(b.level ^ 1, 1 / bitrate)                 # final transition ends the last bit
        b.add(0, gap)
    return b.signal(50e-6)


def manchester(bits, bitrate: float, rate: float, idle: int = 0, gap: float = 0.0, frames: int = 1) -> Signal:
    """IEEE 802.3 Manchester (0 = high→low, 1 = low→high), `frames` copies separated by gap."""
    b = Builder(rate, idle, 10 / bitrate)
    h = 0.5 / bitrate
    for _ in range(frames):
        for x in bits:
            b.add(0 if x else 1, h).add(1 if x else 0, h)
        b.add(idle, gap or 10 / bitrate)
    return b.signal(10 / bitrate)


# ---------------------------------------------------------------------------
# Periodic signals, noise
# ---------------------------------------------------------------------------

def pwm(freq: float, duty: float, duration: float, rate: float = 20e6, lead: float = 0.0) -> Signal:
    n = int(round(duration * rate))
    per = rate / freq
    k = np.arange(int(duration * freq) + 1)
    rise = np.round(lead * rate + k * per).astype(np.int64)
    fall = np.round(lead * rate + k * per + duty * per).astype(np.int64)
    e = np.sort(np.concatenate((rise, fall)))
    e = e[(e > 0) & (e < n)]
    return Signal(1 if lead == 0 else 0, e.astype(np.int32), n)     # starts with a high phase


def servo(pulses_ms, rate: float = 1e6, freq: float = 50) -> Signal:
    b = Builder(rate, 0)
    for p in pulses_ms:
        b.add(1, p * 1e-3).add(0, 1 / freq - p * 1e-3)
    return b.signal()


def burst_clock(freq: float, cycles: int, bursts: int, gap: float, rate: float = 20e6, idle: int = 0) -> Signal:
    b = Builder(rate, idle, gap)
    for _ in range(bursts):
        for _ in range(cycles):
            b.add(1 - idle, 0.5 / freq).add(idle, 0.5 / freq)
        b.add(idle, gap)
    return b.signal()


def noise(n_edges: int, mean_s: float, rate: float = 20e6, seed: int = 0) -> Signal:
    """Random edges with exponential spacing."""
    rng = np.random.default_rng(seed)
    t = np.cumsum(rng.exponential(mean_s * rate, n_edges)).astype(np.int64) + 1
    t = np.unique(t)
    return Signal(int(rng.integers(2)), t.astype(np.int32), int(t[-1] + mean_s * rate) + 2)


def constant(level: int, n: int) -> Signal:
    return Signal(level, np.zeros(0, np.int32), n)


def pad(sig: Signal, n: int) -> Signal:
    """Same signal in a capture of n samples (cut or extended with the last level)."""
    e = sig.e[sig.e < n]
    return Signal(sig.l0, e, n)
