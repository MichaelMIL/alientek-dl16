"""
atk.analysis — signal processing for ATK captures.

A channel is stored as an edge list (`Signal`): initial level + sorted sample indices
where the level toggles. That is lossless, tiny for typical signals, and makes
waveform summaries, measurements and decoders cheap.

  * packed_edges()      packed LSB-first bits → (l0, edges)
  * Signal.wave()       per-pixel summary or exact edges for a view range
  * decode_uart/spi/i2c/can/onewire/ws2812  protocol decoders → annotation dicts
  * export_sr/vcd/csv/bin  file exporters (single capture or a whole session)
"""
from __future__ import annotations

import io, zipfile
import re

import numpy as np

SAMPLE_RATE = 20_000_000
NCH = 16


# ---------------------------------------------------------------------------
# Edges
# ---------------------------------------------------------------------------

def packed_edges(p: np.ndarray) -> tuple[int, np.ndarray]:
    """p: uint8 packed samples, LSB = earliest. Returns (initial level, edges int32).
    An edge at index i means sample i is the first sample with the new level."""
    p = np.asarray(p, dtype=np.uint8)
    if len(p) == 0:
        return 0, np.zeros(0, np.int32)
    l0 = int(p[0] & 1)
    # transitions between bytes: last bit (bit7) of byte i vs first bit (bit0) of byte i+1
    bnd = (np.nonzero((p[1:] & 1) != (p[:-1] >> 7))[0] + 1).astype(np.int64) * 8
    # transitions inside a byte: bit k != bit k+1  (k = 0..6)
    x = (p ^ (p >> 1)) & 0x7F
    idx = np.nonzero(x)[0]
    if len(idx):
        bits = np.unpackbits(x[idx][:, None], axis=1, bitorder="little")[:, :7]
        r, k = np.nonzero(bits)
        inner = idx[r].astype(np.int64) * 8 + k + 1
        e = np.concatenate([bnd, inner])
        e.sort()
    else:
        e = bnd
    return l0, e.astype(np.int32)


def rle_edges(counts: np.ndarray, values: np.ndarray, nsamples: int,
              chunk: int = 2_000_000) -> tuple[int, np.ndarray]:
    """Like packed_edges() for an RLE channel (driver.split_rle), without expanding the runs.
    Channels of one capture have different amounts of surplus data at the start and are
    aligned at the end: the last `nsamples` samples are used."""
    total = int(counts.sum(dtype=np.int64)) * 8
    skip = total - nsamples
    if len(counts) == 0 or skip < 0:
        return 0, np.zeros(0, np.int32)
    parts, pos, last, before, first = [], -skip, None, 0, int(values[0] & 1)
    for o in range(0, len(counts), chunk):
        c, b = counts[o:o + chunk].astype(np.int64), values[o:o + chunk]
        mixed = (b != 0) & (b != 0xFF)                # bytes with edges inside: one entry per byte
        v = np.repeat(b, np.where(mixed, c, 1))
        n = np.repeat(np.where(mixed, 1, c), np.where(mixed, c, 1))
        end = pos + np.cumsum(n) * 8
        start = end - n * 8
        pos = int(end[-1])
        prev = np.empty_like(v)
        prev[1:] = v[:-1] >> 7
        prev[0] = v[0] & 1 if last is None else last
        last = v[-1] >> 7
        x = (v ^ (v >> 1)) & 0x7F
        idx = np.nonzero(x)[0]
        r, k = np.nonzero(np.unpackbits(x[idx][:, None], axis=1, bitorder="little")[:, :7])
        e = np.sort(np.concatenate([start[(v & 1) != prev], start[idx[r]] + k + 1]))
        before += int(np.count_nonzero(e <= 0))       # edges in the dropped part set the first level
        parts.append(e[e > 0].astype(np.int32))
    return first ^ (before & 1), np.concatenate(parts)


class Signal:
    __slots__ = ("l0", "e", "n")

    def __init__(self, l0: int, e: np.ndarray, n: int):
        self.l0, self.e, self.n = int(l0), np.asarray(e, np.int32), int(n)

    @property
    def nedges(self) -> int:
        return len(self.e)

    def level_at(self, t) -> np.ndarray:
        t = np.asarray(t)
        return (self.l0 ^ (np.searchsorted(self.e, t, side="right") & 1)).astype(np.uint8)

    def after_edge_levels(self) -> np.ndarray:
        """Level right after each edge."""
        return (self.l0 ^ ((np.arange(len(self.e)) + 1) & 1)).astype(np.uint8)

    def to_bits(self) -> np.ndarray:
        d = np.zeros(self.n, np.uint8)
        d[self.e] = 1
        return (np.cumsum(d, dtype=np.uint32) & 1).astype(np.uint8) ^ self.l0

    def filtered(self, samples: int) -> "Signal":
        """Glitch filter: without pulses of up to `samples` samples. The level changes only when
        the input stays there longer; the pieces at both ends of the capture are kept."""
        if samples <= 0 or not len(self.e):
            return self
        start = np.concatenate(([0], self.e)).astype(np.int64)
        keep = np.diff(np.concatenate((start, [self.n]))) > samples
        keep[0] = keep[-1] = True
        lv = (self.l0 ^ (np.arange(len(start)) & 1))[keep]
        start = start[keep]
        chg = np.nonzero(lv[1:] != lv[:-1])[0] + 1
        return Signal(self.l0, start[chg], self.n)

    def high_fraction(self) -> float:
        if not len(self.e):
            return float(self.l0)
        b = np.concatenate(([0], self.e, [self.n])).astype(np.int64)
        seg = np.diff(b)
        lv = self.l0 ^ (np.arange(len(seg)) & 1)
        return float(seg[lv == 1].sum() / self.n)

    def wave(self, start: int, end: int, px: int) -> dict:
        """Exact edges if few, else a per-pixel string of '0'/'1'/'2'(=mixed)."""
        start, end = max(0, int(start)), min(self.n, int(end))
        lo = int(np.searchsorted(self.e, start, side="right"))
        hi = int(np.searchsorted(self.e, end, side="left"))
        l0 = int(self.l0 ^ (lo & 1))
        if hi - lo <= px * 2:
            return {"l0": l0, "e": self.e[lo:hi].tolist()}
        bounds = np.linspace(start, end, px + 1)
        cnt = np.searchsorted(self.e, bounds, side="right")
        n_in = np.diff(cnt)
        lvl = self.l0 ^ (cnt[:-1] & 1)
        b = np.where(n_in > 0, 2, lvl).astype(np.uint8) + 48
        return {"l0": l0, "b": b.tobytes().decode()}

    def stats(self, rate: float) -> dict:
        """Per-channel summary: activity, pulse widths and (for periodic signals) frequency."""
        out = {"edges": int(len(self.e)), "initial_level": self.l0,
               "final_level": int(self.l0 ^ (len(self.e) & 1)),
               "high_fraction": round(self.high_fraction(), 6)}
        if len(self.e) == 0:
            return out
        out["first_edge_s"] = float(self.e[0] / rate)
        out["last_edge_s"] = float(self.e[-1] / rate)
        if len(self.e) >= 2:
            seg = np.diff(self.e).astype(np.int64)               # complete pulses between edges
            lv = self.after_edge_levels()[:-1]                    # level during each pulse
            hi, lo = seg[lv == 1], seg[lv == 0]
            out["min_pulse_s"] = float(seg.min() / rate)
            out["max_pulse_s"] = float(seg.max() / rate)
            if len(hi):
                out["median_high_s"] = float(np.median(hi) / rate)
            if len(lo):
                out["median_low_s"] = float(np.median(lo) / rate)
            rising = self.e[self.after_edge_levels() == 1].astype(np.int64)
            if len(rising) >= 3:
                per = np.diff(rising)
                med = float(np.median(per))
                out["median_period_s"] = med / rate
                out["frequency_hz"] = rate / med
                # periodic if most periods are within 5 % of the median
                out["periodic"] = bool(np.mean(np.abs(per - med) <= 0.05 * med + 1) > 0.9)
                if len(hi) and out["periodic"]:
                    out["duty_cycle"] = float(np.median(hi) / med)
        return out

    def edges_between(self, start: int, end: int, limit: int) -> dict:
        lo = int(np.searchsorted(self.e, start, side="left"))
        hi = int(np.searchsorted(self.e, end, side="left"))
        sel = self.e[lo:min(hi, lo + limit)]
        return {"level_at_start": int(self.level_at([start])[0]), "edges": sel.tolist(),
                "levels_after": (self.l0 ^ ((np.arange(lo, lo + len(sel)) + 1) & 1)).tolist(),
                "total_in_range": hi - lo, "truncated": hi - lo > limit}

    def measure(self, t: int) -> dict:
        """Pulse / period / duty around sample t."""
        i = int(np.searchsorted(self.e, t, side="right"))  # edges ≤ t
        lvl = int(self.l0 ^ (i & 1))
        prev = int(self.e[i - 1]) if i > 0 else None
        nxt = int(self.e[i]) if i < len(self.e) else None
        nxt2 = int(self.e[i + 1]) if i + 1 < len(self.e) else None
        prev2 = int(self.e[i - 2]) if i > 1 else None
        out = {"level": lvl, "prev": prev, "next": nxt}
        if prev is not None and nxt is not None:
            out["width"] = nxt - prev
            # full period: this pulse + adjacent opposite pulse
            if nxt2 is not None:
                out["period"] = nxt2 - prev
                hi = (nxt - prev) if lvl else (nxt2 - nxt)
                out["duty"] = hi / (nxt2 - prev)
            elif prev2 is not None:
                out["period"] = nxt - prev2
        return out


def signals_from_packed(packed: list[np.ndarray]) -> list[Signal]:
    out = []
    for p in packed:
        l0, e = packed_edges(p)
        out.append(Signal(l0, e, len(p) * 8))
    return out


def signals_from_raw(raw: bytes, depth: int, block: int = 32768) -> list[Signal]:
    """Signals of a (non-RLE) raw stream, `block` frames at a time: long captures need little
    more memory than the raw data."""
    from atk.driver import FRAME, channel_payloads
    nbytes = -(-depth // 8)
    parts = [[] for _ in range(NCH)]
    pos, first, last = [0] * NCH, [0] * NCH, [None] * NCH
    view = memoryview(raw)
    for o in range(0, len(raw), block * FRAME):
        for c, pieces in enumerate(channel_payloads(view[o:o + block * FRAME])):
            if not pieces:
                continue
            p = np.concatenate(pieces)[:nbytes - pos[c]]
            if not len(p):
                continue
            l0, e = packed_edges(p)
            if last[c] is None:
                first[c] = l0
            elif l0 != last[c]:
                e = np.concatenate([[0], e])
            parts[c].append((e.astype(np.int64) + pos[c] * 8).astype(np.int32))
            last[c] = int(p[-1] >> 7)
            pos[c] += len(p)
    # channels the device did not send (disabled) come back as all-low
    return [Signal(first[c], np.concatenate(parts[c]) if parts[c] else np.zeros(0, np.int32),
                   (pos[c] or nbytes) * 8) for c in range(NCH)]


def signals_from_capture(cap) -> list[Signal]:
    """16 Signals of a driver.Capture; RLE captures are not expanded."""
    if not cap.rle:
        return signals_from_raw(cap.raw, cap.depth)
    n = cap.nsamples
    return [Signal(*rle_edges(c, v, n), n) for c, v in cap.runs]


def find_waveform(signals: list[Signal], conditions: dict[int, str], start: int = 0,
                  end: int | None = None) -> np.ndarray:
    """Sample positions in [start, end) where all conditions hold at once — codes as for the
    hardware trigger: R/F/C edges, 1/0 levels (right after the edge), X ignored. With levels only:
    the positions where the combination begins (and `start` itself if it holds there)."""
    conds = {int(c): str(v).upper() for c, v in conditions.items() if str(v).upper() != "X"}
    if not conds or any(v not in "RFC10" or len(v) != 1 or not 0 <= c < len(signals)
                        for c, v in conds.items()):
        raise ValueError("conditions must be {channel: R | F | C | 1 | 0}")
    end = min(s.n for s in signals) if end is None else end
    t = None
    for c, v in conds.items():
        if v in "RFC":
            s = signals[c]
            e = s.e if v == "C" else s.e[s.after_edge_levels() == (v == "R")]
            t = e if t is None else np.intersect1d(t, e, assume_unique=True)
    levels = {c: int(v) for c, v in conds.items() if v in "10"}
    hold = lambda x: np.logical_and.reduce([signals[c].level_at(x) == v for c, v in levels.items()])
    if t is not None:
        t = t[(t >= start) & (t < end)]
        return t[hold(t)] if levels and len(t) else t
    t = np.unique(np.concatenate([signals[c].e for c in levels]))
    t = t[(t > start) & (t < end)]
    ok = hold(np.concatenate(([start], t)).astype(np.int64))
    return np.concatenate(([start], t)).astype(np.int64)[ok & ~np.concatenate(([False], ok[:-1]))]


# ---------------------------------------------------------------------------
# Decoders → annotations {s, e, row, text, val, kind}
#   kind: "data" | "ctrl" | "err"
# ---------------------------------------------------------------------------

def _fmt(v: int, fmt: str, bits: int = 8) -> str:
    if fmt == "hex":
        return f"{v:0{(bits + 3) // 4}X}"
    if fmt == "dec":
        return str(v)
    if fmt == "bin":
        return f"{v:0{bits}b}"
    # ascii
    if v == 0x0A:
        return "\\n"
    if v == 0x0D:
        return "\\r"
    if v == 0x09:
        return "\\t"
    if 0x20 <= v < 0x7F:
        return chr(v)
    return f"{v:02X}"


def decode_uart(sig: Signal, rate: float, baud: int = 115200, data_bits: int = 8,
                parity: str = "none", stop_bits: float = 1, invert: bool = False,
                msb_first: bool = False, fmt: str = "ascii", row: str = "UART") -> list[dict]:
    spb = rate / baud
    idle = 0 if invert else 1
    if not len(sig.e):
        return []
    after = sig.after_edge_levels()
    cand = sig.e[after != idle].astype(np.int64)
    npar = 0 if parity == "none" else 1
    nbits = data_bits + npar
    offs = (np.arange(1, 1 + nbits) + 0.5) * spb          # centres of data(+parity) bits
    stop_off = (1 + nbits + 0.5) * spb
    frame = (1 + nbits + stop_bits) * spb
    out, next_ok = [], -1.0
    for s in cand:
        if s < next_ok:
            continue
        if s + frame > sig.n:
            break
        pts = np.concatenate(([s + 0.5 * spb], s + offs, [s + stop_off])).astype(np.int64)
        lv = sig.level_at(pts)
        if invert:
            lv = 1 - lv
        if lv[0] != 0:          # start bit didn't hold → glitch
            continue
        db = lv[1:1 + data_bits]
        if msb_first:
            db = db[::-1]
        v = int(np.dot(db.astype(np.int64), 1 << np.arange(data_bits)))
        err = []
        if npar:
            p = int(lv[1 + data_bits])
            ones = int(db.sum()) + p
            if (parity == "even" and ones % 2) or (parity == "odd" and ones % 2 == 0):
                err.append("parity")
        if lv[-1] != 1:
            err.append("frame")
        out.append({"s": int(s), "e": int(s + frame), "row": row, "val": v,
                    "text": _fmt(v, fmt, data_bits), "kind": "err" if err else "data",
                    **({"err": ",".join(err)} if err else {})})
        next_ok = s + (1 + nbits + stop_bits - 0.5) * spb
    return out


def find_uart(sig: Signal, rate: float, data: bytes, baud: int = 115200) -> list[int]:
    """Start samples of every occurrence of `data` in the 8N1 bytes of a channel (software
    serial trigger). Frames with errors break a match."""
    ann = decode_uart(sig, rate, baud)
    if not data or len(ann) < len(data):
        return []
    sep = [a["kind"] == "err" for a in ann]
    vals = bytes(a["val"] for a in ann)
    out, i = [], vals.find(data)
    while i >= 0:
        if not any(sep[i:i + len(data)]):
            out.append(ann[i]["s"])
        i = vals.find(data, i + 1)
    return out


def decode_spi(clk: Signal, mosi: Signal | None, miso: Signal | None, cs: Signal | None,
               cpol: int = 0, cpha: int = 0, bits: int = 8, msb_first: bool = True,
               cs_active_low: bool = True, fmt: str = "hex", row: str = "SPI") -> list[dict]:
    if not len(clk.e):
        return []
    rising = (cpol ^ cpha) == 0
    se = clk.e[clk.after_edge_levels() == (1 if rising else 0)].astype(np.int64)
    if cs is not None:
        act = cs.level_at(se) == (0 if cs_active_low else 1)
        se = se[act]
        grp = np.searchsorted(cs.e, se, side="right") if len(se) else se
    else:
        grp = np.zeros(len(se), np.int64)
    if not len(se):
        return []
    lines = [(n, s) for n, s in (("MOSI", mosi), ("MISO", miso)) if s is not None]
    levels = {n: s.level_at(se) for n, s in lines}
    period = int(np.median(np.diff(se))) if len(se) > 1 else 1
    out = []
    # split into groups (one CS assertion each), then into words
    cuts = np.nonzero(np.diff(grp))[0] + 1
    starts = np.concatenate(([0], cuts))
    ends = np.concatenate((cuts, [len(se)]))
    w = 1 << np.arange(bits)[::-1] if msb_first else 1 << np.arange(bits)
    for a, b in zip(starts, ends):
        nw = (b - a) // bits
        for k in range(nw):
            i0, i1 = a + k * bits, a + (k + 1) * bits
            s0, s1 = int(se[i0] - period // 2), int(se[i1 - 1] + period // 2)
            for n, _ in lines:
                v = int(np.dot(levels[n][i0:i1].astype(np.int64), w))
                out.append({"s": s0, "e": s1, "row": f"{row} {n}", "val": v,
                            "text": _fmt(v, fmt, bits), "kind": "data"})
    return out


def decode_i2c(scl: Signal, sda: Signal, fmt: str = "hex", row: str = "I2C") -> list[dict]:
    addr, rw = 0, 0
    if not len(scl.e) or not len(sda.e):
        return []
    sda_e = sda.e.astype(np.int64)
    sda_after = sda.after_edge_levels()
    scl_hi = scl.level_at(sda_e) == 1
    ev = []  # (t, kind, value)
    for t, a, h in zip(sda_e, sda_after, scl_hi):
        if h:
            ev.append((int(t), "S" if a == 0 else "P", 0))
    rise = scl.e[scl.after_edge_levels() == 1].astype(np.int64)
    vals = sda.level_at(rise)
    ev += [(int(t), "b", int(v)) for t, v in zip(rise, vals)]
    ev.sort(key=lambda x: (x[0], 0 if x[1] != "b" else 1))

    out, bits, bstart, state, first, last_t = [], [], 0, "idle", True, 0
    for t, kind, v in ev:
        if kind in "SP":
            if kind == "S":
                out.append({"s": t, "e": t + 40, "row": row,
                            "text": "Sr" if state != "idle" else "S", "kind": "ctrl"})
                state, first, bits = "addr", True, []
            else:
                out.append({"s": t, "e": t + 40, "row": row, "text": "P", "kind": "ctrl"})
                state, bits = "idle", []
            continue
        if state == "idle":
            continue
        if not bits:
            bstart = t
        bits.append(v)
        last_t = t
        if len(bits) == 9:
            byte = int("".join(map(str, bits[:8])), 2)
            ack = bits[8] == 0
            if first:
                addr, rw = byte >> 1, byte & 1
                txt = f"{'R' if rw else 'W'} {addr:02X}"
                first = False
            else:
                txt = _fmt(byte, fmt)
            # the master NACKs the last byte of a read: normal, not an error
            ok = ack or (rw == 1 and txt != f"R {addr:02X}")
            out.append({"s": bstart, "e": last_t, "row": row, "val": byte,
                        "text": txt + ("" if ack else " NACK"),
                        "kind": "data" if ok else "err"})
            bits = []
    return out


def _put(out: list, row: str, s, t, text: str, kind: str = "ctrl", val=None, err=None, **kw):
    a = {"s": int(s), "e": int(t), "row": row, "text": text, "kind": kind, **kw}
    if val is not None:
        a["val"] = int(val)
    if err:
        a["err"] = err
    out.append(a)


def can_crc15(bits) -> int:
    """CAN CRC-15 (poly 0x4599, init 0) over destuffed bits SOF … end of data."""
    crc = 0
    for b in bits:
        x = b ^ (crc >> 14)
        crc = (crc << 1) & 0x7FFF
        if x:
            crc ^= 0x4599
    return crc


def decode_can(sig: Signal, rate: float, bitrate: int = 500_000, sample_point: float = 0.75,
               fmt: str = "hex", row: str = "CAN") -> list[dict]:
    """Classic CAN 2.0A/B on the CAN_RX logic line (recessive = 1). Hard sync on SOF (falling
    edge after ≥ 10.5 recessive bits), resync on every falling edge, bits sampled at
    `sample_point`, stuff bits removed. Checks stuffing, CRC-15, delimiters, ACK and EOF."""
    if not len(sig.e):
        return []
    from bisect import bisect_right
    spb = rate / bitrate
    e = sig.e.astype(np.int64)
    after = sig.after_edge_levels()
    fi = np.nonzero(after == 0)[0]
    prev = np.where(fi > 0, e[np.maximum(fi - 1, 0)], 0)
    sofs = e[fi[e[fi] - prev >= 10.5 * spb]].tolist()
    win = int(200 * spb) + 2                       # longest frame incl. stuff bits < 160 bits
    out, done = [], -1
    put = lambda *a, **k: _put(out, row, *a, **k)
    num = lambda bits: int("".join(map(str, bits)), 2)

    for sof in sofs:
        if sof < done:
            continue
        i0, i1 = np.searchsorted(e, [sof, sof + win])
        E = e[i0:i1].tolist()
        F = [t for t, a in zip(E, after[i0:i1].tolist()) if a == 0]
        base = sig.l0 ^ (int(i0) & 1)               # level before the SOF edge
        st = [float(sof), 0]                         # nominal start of the next bit, index in F

        def raw_bit():
            """Next raw bit (level, start, end); re-anchors to a falling edge within ±½ bit."""
            pos, j = st
            while j < len(F) and F[j] < pos - 0.5 * spb:
                j += 1
            if j < len(F) and F[j] < pos + 0.5 * spb:
                pos, j = float(F[j]), j + 1
            t = pos + sample_point * spb
            st[:] = pos + spb, j
            if t >= sig.n:
                raise EOFError
            if t >= sof + win:                       # only on garbage (pulled back by edges)
                raise ValueError
            return base ^ (bisect_right(E, int(t)) & 1), pos, pos + spb

        bits, bs, be = [], [], []                    # destuffed bits, their start / end samples
        run_v, run_n, need, err, ek = -1, 0, None, None, "stuff"
        try:
            while need is None or len(bits) < need or run_n == 5:
                v, s, t = raw_bit()
                if run_n == 5:                       # stuff bit (also after the last CRC bit)
                    if v == run_v:
                        err = t
                        break
                    run_v, run_n = v, 1
                    be[-1] = t
                    continue
                run_n, run_v = (run_n + 1 if v == run_v else 1), v
                bits.append(v); bs.append(s); be.append(t)
                if need is None and len(bits) >= 19 and bits[13] == 0:      # standard: IDE = 0
                    ext, f_dlc, rtr = False, 15, bits[12]
                elif need is None and len(bits) >= 39 and bits[13] == 1:    # extended: IDE = 1
                    ext, f_dlc, rtr = True, 35, bits[32]
                else:
                    continue
                dlc = num(bits[f_dlc:f_dlc + 4])
                nd = 0 if rtr else min(dlc, 8)
                need = f_dlc + 4 + 8 * nd + 15
            if err is None:
                tail = [raw_bit() for _ in range(10)]    # CRC delim, ACK slot, ACK delim, EOF ×7
        except EOFError:
            break
        except ValueError:
            err, ek = st[0], "form"
        if err is not None:
            put(sof, err, f"{ek} error", "err", err=ek)
            done = err
            continue
        ident = (num(bits[1:12]) << 18 | num(bits[14:32])) if ext else num(bits[1:12])
        put(sof, be[0], "SOF")
        put(bs[1], be[32 if ext else 12], (f"ID {ident:08X} ext" if ext else f"ID {ident:03X}")
            + (" RTR" if rtr else ""), "data", ident)
        put(bs[f_dlc], be[f_dlc + 3], f"DLC {dlc}", val=dlc)
        for k in range(nd):
            a = f_dlc + 4 + 8 * k
            b = num(bits[a:a + 8])
            put(bs[a], be[a + 7], _fmt(b, fmt), "data", b)
        c0 = need - 15
        crc, calc = num(bits[c0:need]), can_crc15(bits[:c0])
        if crc == calc:
            put(bs[c0], be[-1], f"CRC {crc:04X}", val=crc)
        else:
            put(bs[c0], be[-1], f"CRC {crc:04X}≠{calc:04X}", "err", crc, "crc")
        lv = [b[0] for b in tail]
        if lv[0] != 1:
            put(tail[0][1], tail[0][2], "CRC delim", "err", err="form")
        put(tail[1][1], tail[1][2], "ACK" if lv[1] == 0 else "NACK", "ctrl" if lv[1] == 0 else "err",
            err=None if lv[1] == 0 else "ack")
        if lv[2] != 1:
            put(tail[2][1], tail[2][2], "ACK delim", "err", err="form")
        eof_ok = all(lv[3:])
        put(tail[3][1], tail[9][2], "EOF" if eof_ok else "EOF error", "ctrl" if eof_ok else "err",
            err=None if eof_ok else "form")
        done = tail[9][2] if eof_ok else tail[2][2]
    return out


ONEWIRE_ROM = {0x33: "READ ROM", 0x55: "MATCH ROM", 0xCC: "SKIP ROM", 0xF0: "SEARCH ROM",
               0xEC: "ALARM SEARCH", 0x3C: "OVERDRIVE SKIP", 0x69: "OVERDRIVE MATCH", 0xA5: "RESUME"}


def decode_onewire(sig: Signal, rate: float, overdrive: bool = False, threshold_us: float = 15,
                   fmt: str = "hex", row: str = "1-Wire") -> list[dict]:
    """1-Wire (idle high). Low pulses ≥ 400 µs are resets (a 40–300 µs pulse starting ≤ 80 µs
    later is the presence), up to 200 µs bit slots: low ≤ threshold_us → 1, longer → 0
    (15 µs = the master's sample point). Bytes LSB first; the first byte after a reset is
    the ROM command, SEARCH ROM triplets are assembled into the ROM found. overdrive=True
    divides all times by 8."""
    if not len(sig.e):
        return []
    us = rate * 1e-6 / (8 if overdrive else 1)      # samples per (scaled) µs
    e = sig.e.astype(np.int64)
    fi = np.nonzero(sig.after_edge_levels() == 0)[0]
    fi = fi[fi + 1 < len(e)]                         # low pulses with their release
    F, R = e[fi].tolist(), e[fi + 1].tolist()
    out, bits, bt, state, i = [], [], [], "data", 0
    put = lambda *a, **k: _put(out, row, *a, **k)

    def flush():
        if state == "search" and bits:
            if len(bits) == 192:                     # 64 × (bit, complement, direction)
                rom = sum(b << k for k, b in enumerate(bits[2::3]))
                put(bt[0][0], bt[-1][1], f"ROM {rom:016X}", "data", rom)
            else:
                put(bt[0][0], bt[-1][1], f"search ({len(bits)} slots)")
        elif bits:
            put(bt[0][0], bt[-1][1], f"{len(bits)} bits", "err", err="incomplete")
        bits.clear(); bt.clear()

    while i < len(F):
        f, r = F[i], R[i]
        i += 1
        if r - f >= 400 * us:                        # reset (+ presence)
            flush()
            put(f, r, "RESET")
            if i < len(F) and F[i] - r <= 80 * us and 40 * us <= R[i] - F[i] <= 300 * us:
                put(F[i], R[i], "PRESENCE")
                i += 1
            else:
                put(r, r + 240 * us, "no presence", "err", err="presence")
            state = "rom"
            continue
        if r - f > 200 * us:
            flush()
            put(f, r, "bad slot", "err", err="timing")
            continue
        bits.append(0 if r - f > threshold_us * us else 1)
        bt.append((f, max(r, f + 60 * us)))
        if state == "search":
            if len(bits) == 192:
                flush()
                state = "data"
        elif len(bits) == 8:
            v = sum(b << k for k, b in enumerate(bits))
            s, t = bt[0][0], bt[-1][1]
            bits.clear(); bt.clear()
            name = ONEWIRE_ROM.get(v) if state == "rom" else None
            put(s, t, f"{name} ({v:02X})" if name else _fmt(v, fmt), "ctrl" if name else "data", v)
            state = "search" if name and v in (0xF0, 0xEC) else "data"
    flush()
    return out


def decode_ws2812(sig: Signal, rate: float, order: str = "GRB", t0h_max_us: float = 0.6,
                  t1h_min_us: float = 0.6, reset_us: float = 20, row: str = "WS2812") -> list[dict]:
    """WS2812 / NeoPixel (800 kHz, idle low). Each bit is a high pulse: ≤ t0h_max_us → 0,
    ≥ t1h_min_us → 1 (in between or > 3 µs: timing error). A low gap > reset_us ends a frame.
    8 bits per colour in `order` (GRB; RGBW etc. give 32 bits), MSB first. Each LED becomes
    "#RRGGBB" with val 0xRRGGBB, idx = position in the frame, color for the viewer."""
    if not len(sig.e):
        return []
    us, order = rate * 1e-6, order.upper()
    nb = 8 * len(order)
    e = sig.e.astype(np.int64)
    ri = np.nonzero(sig.after_edge_levels() == 1)[0]
    ri = ri[ri + 1 < len(e)]
    if not len(ri):
        return []
    rise, fall = e[ri], e[ri + 1]
    high = fall - rise
    bit = (high >= t1h_min_us * us).astype(np.int64)
    bad = ((high > t0h_max_us * us) & (high < t1h_min_us * us)) | (high > 3 * us)
    nxt = np.concatenate((rise[1:], [sig.n]))
    gap = nxt - fall > reset_us * us                 # a frame ends after this bit
    ends = np.nonzero(gap)[0] + 1
    if not len(ends) or ends[-1] != len(rise):
        ends = np.append(ends, len(rise))
    starts = np.concatenate(([0], ends[:-1]))
    period = int(np.median(np.diff(rise))) if len(rise) > 1 else int(1.25 * us)
    w = 1 << np.arange(nb, dtype=np.int64)[::-1]
    out = []
    put = lambda *a, **k: _put(out, row, *a, **k)
    for a, b in zip(starts.tolist(), ends.tolist()):
        for k in range((b - a) // nb):
            i0, i1 = a + k * nb, a + (k + 1) * nb
            v = int(np.dot(bit[i0:i1], w))
            c = {ch: (v >> (nb - 8 - 8 * j)) & 0xFF for j, ch in enumerate(order)}
            rgb = c.get("R", 0) << 16 | c.get("G", 0) << 8 | c.get("B", 0)
            t1 = rise[i1] if i1 < b else min(rise[i1 - 1] + period, nxt[i1 - 1])
            er = bool(bad[i0:i1].any())
            put(rise[i0], t1, f"#{rgb:06X}" + (f" W{c['W']:02X}" if "W" in c else ""),
                "err" if er else "data", rgb, "timing" if er else None, idx=k, color=f"#{rgb:06X}")
        if (b - a) % nb:
            put(rise[b - (b - a) % nb], fall[b - 1], f"{(b - a) % nb} bits", "err", err="incomplete")
        if gap[b - 1]:
            put(fall[b - 1], nxt[b - 1], "RESET")
    return out


_HEX_TOKEN = re.compile(r"(?<![0-9A-Za-z])(?:0x)?([0-9A-Fa-f]{1,2})(?![0-9A-Za-z])")


def _ann_bytes(a: dict) -> list[int]:
    """Byte values an annotation shows: a single character → its value (UART text), else the hex
    numbers in its text ("W 50" → 0x50, "00 EF 40 18"), else its value."""
    t, v = str(a.get("text", "")), a.get("val")
    if isinstance(v, int) and len(t) == 1:
        return [v]
    toks = [int(m, 16) for m in _HEX_TOKEN.findall(t)]
    return toks or ([v] if isinstance(v, int) and 0 <= v < 256 else [])


def find_decoded(ann: list[dict], match: str) -> list[int]:
    """Start samples where decoded data matches — a software trigger for any decoder.
    match "0x50 10 …" (starts with 0x): these bytes one after another in one decoder row;
    otherwise text, case-insensitive, inside one annotation or across a row of one-character
    annotations (UART text)."""
    match = match.strip()
    if not match:
        return []
    rows: dict[str, list[dict]] = {}
    for a in ann:
        if a.get("kind") == "data":
            rows.setdefault(a["row"], []).append(a)
    hits = set()
    if match.lower().startswith("0x"):
        want = [int(x, 16) for x in re.findall(r"[0-9A-Fa-f]{1,2}", match.lower().replace("0x", " "))]
        for items in rows.values():
            seq = [(b, a["s"]) for a in sorted(items, key=lambda a: a["s"]) for b in _ann_bytes(a)]
            vals = [b for b, _ in seq]
            for k in range(len(vals) - len(want) + 1):
                if vals[k:k + len(want)] == want:
                    hits.add(seq[k][1])
        return sorted(hits)
    m = match.lower()
    for items in rows.values():
        items = sorted(items, key=lambda a: a["s"])
        for a in items:
            if m in str(a["text"]).lower():
                hits.add(a["s"])
        chars = [(a["s"], str(a["text"])) for a in items if len(str(a["text"])) == 1]
        text = "".join(c for _, c in chars).lower()
        k = text.find(m)
        while k >= 0:
            hits.add(chars[k][0])
            k = text.find(m, k + 1)
    return sorted(hits)


def run_decoders(signals: list[Signal], rate: float, decoders: list[dict]) -> list[dict]:
    """decoders: [{type, name?, ch:{...}, ...params}] → annotations sorted by start."""
    out = []

    def sig(i):
        return signals[int(i)] if i is not None and i != "" and int(i) >= 0 else None

    for d in decoders:
        try:
            t, ch, name = d.get("type"), d.get("ch", {}), d.get("name") or d.get("type", "?").upper()
            if t == "uart":
                for role in ("rx", "tx"):
                    s = sig(ch.get(role))
                    if s is not None:
                        out += decode_uart(s, rate, int(d.get("baud", 115200)),
                                           int(d.get("data_bits", 8)), d.get("parity", "none"),
                                           float(d.get("stop_bits", 1)), bool(d.get("invert")),
                                           bool(d.get("msb_first")), d.get("fmt", "ascii"),
                                           row=f"{name} {role.upper()}")
            elif t == "spi":
                c = sig(ch.get("clk"))
                if c is not None:
                    out += decode_spi(c, sig(ch.get("mosi")), sig(ch.get("miso")), sig(ch.get("cs")),
                                      int(d.get("cpol", 0)), int(d.get("cpha", 0)),
                                      int(d.get("bits", 8)), d.get("order", "msb") == "msb",
                                      d.get("cs_pol", "low") == "low", d.get("fmt", "hex"), row=name)
            elif t == "sigrok":
                from atk import sigrok
                ids = d.get("ids") or []
                ids = [v for _, v in sorted(ids.items(), key=lambda kv: int(kv[0]))] if isinstance(ids, dict) else list(ids)
                ids = [i for i in ids if i]
                chans = {k: int(v) for k, v in (d.get("ch") or {}).items() if v not in (None, "", -1)}
                start, end = int(d.get("start") or 0), d.get("end")
                busy = sum(int(((signals[c].e >= start) & (signals[c].e < (end or signals[c].n))).sum())
                           for c in set(chans.values()))
                if busy > int(d.get("max_edges", 3_000_000)):
                    raise ValueError(f"{busy:,} edges — too many for the sigrok decoders here "
                                     "(≈ 650 k edges/s); decode a time window")
                out += sigrok.decode(signals, rate, ids, chans, d.get("options") or {},
                                     row_prefix=f"{name} · ", start=start, end=end, bits=bool(d.get("bits")))
            elif t == "i2c":
                a, b = sig(ch.get("scl")), sig(ch.get("sda"))
                if a is not None and b is not None:
                    out += decode_i2c(a, b, d.get("fmt", "hex"), row=name)
            elif t == "can":
                s = sig(ch.get("rx"))
                if s is not None:
                    out += decode_can(s, rate, int(d.get("bitrate", 500_000)),
                                      float(d.get("sample_point", 0.75)), d.get("fmt", "hex"), row=name)
            elif t == "onewire":
                s = sig(ch.get("data"))
                if s is not None:
                    out += decode_onewire(s, rate, bool(d.get("overdrive")),
                                          float(d.get("threshold_us", 15)), d.get("fmt", "hex"), row=name)
            elif t == "ws2812":
                s = sig(ch.get("data"))
                if s is not None:
                    out += decode_ws2812(s, rate, str(d.get("order", "GRB")), float(d.get("t0h_max_us", 0.6)),
                                         float(d.get("t1h_min_us", 0.6)), float(d.get("reset_us", 20)), row=name)
            elif t == "auto":
                out += _run_auto(signals, rate, d, name)
        except Exception as e:  # a bad decoder config must not kill the request
            out.append({"s": 0, "e": 1, "row": d.get("name", "?"), "text": f"error: {e}",
                        "kind": "err"})
    out.sort(key=lambda a: a["s"])
    return out


def auto_channels(d: dict) -> list[int]:
    """Channels of an "auto" decoder config: "channels": [2, 5] or "ch": {"0": 2, "1": 5}
    (0-based), sorted, without duplicates / empty entries."""
    src = d.get("channels")
    if src is None:
        ch = d.get("ch") or {}
        src = list(ch.values()) if isinstance(ch, dict) else list(ch)
    out = set()
    for v in src:
        if v is None or v == "" or int(v) < 0:
            continue
        if int(v) >= NCH:
            raise ValueError(f"channel index {v} out of range (0 … {NCH - 1})")
        out.add(int(v))
    return sorted(out)


# role whose channel an auto-detected decoder's rows are drawn under (first one present)
_ANCHOR_ROLES = ("rx", "tx", "data", "sda", "mosi", "miso", "sd", "swdio", "tdi", "tms", "mdio", "d0")


def _run_auto(signals: list[Signal], rate: float, d: dict, name: str) -> list[dict]:
    """Decoder type "auto": detect the protocol(s) on the given channels (atk.autodetect) and
    decode with the best candidates. Rows are "<name> · <label>" (+ the inner decoder's own
    suffix); every annotation carries "ch", the channel it belongs to. Candidates without a
    decoder (clock, PWM, …) give one ctrl annotation with their label."""
    from atk import autodetect
    chans = auto_channels(d)
    if not chans:
        raise ValueError("no channels selected for auto-detection")
    n = min(signals[c].n for c in chans)
    start = max(0, int(d.get("start") or 0))
    end = d.get("end")
    end = n if end in (None, "") else min(n, int(end))
    r = autodetect.detect(signals, rate, chans, start, None if end >= n else end,
                          buses=bool(d.get("buses", True)))
    chname = lambda cs: ", ".join(f"CH{c + 1:02d}" for c in cs)
    out: list[dict] = []
    for cand in r.get("best") or []:
        roles = {k: int(v) for k, v in (cand.get("channels") or {}).items() if v is not None and v != ""}
        anchor = next((roles[k] for k in _ANCHOR_ROLES if k in roles), min(roles.values(), default=chans[0]))
        row = f"{name} · {cand.get('label') or cand.get('protocol', '?')}"
        dec = cand.get("decoder")
        if not dec:
            out.append({"s": start, "e": end, "row": row, "text": cand.get("label") or cand.get("protocol", "?"),
                        "kind": "ctrl", "ch": anchor})
            continue
        inner = dict(dec, name=row)
        if inner.get("type") == "sigrok" and start and not inner.get("start"):
            inner["start"] = start
        if inner.get("type") == "sigrok" and end < n and not inner.get("end"):
            inner["end"] = end
        ann = run_decoders(signals, rate, [inner])
        for a in ann:                     # UART rows end in " RX" / " TX": anchor them to that channel
            suffix = a["row"].rsplit(" ", 1)[-1].lower() if a["row"] != row else ""
            a["ch"] = roles.get(suffix, anchor)
        if start or end < n:              # own decoders run over the whole capture: keep the window
            ann = [a for a in ann if a["e"] > start and a["s"] < end]
        out += ann
    if not out:
        out.append({"s": start, "e": max(start + 1, end), "row": name, "kind": "ctrl", "ch": chans[0],
                    "text": f"no protocol found on {chname(chans)}"})
    return out


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_sr(captures: list, names: list[str], rate: float) -> bytes:
    """sigrok srzip v2. Multiple captures are concatenated (gaps between them dropped)."""
    buf = io.BytesIO()
    rate_s = f"{rate / 1e6:g} MHz" if rate >= 1e6 else f"{rate / 1e3:g} kHz"
    meta = ["[global]", "sigrok version=0.5.2", "", "[device 1]", "capturefile=logic-1",
            f"total probes={NCH}", f"samplerate={rate_s}", "total analog=0"]
    meta += [f"probe{c + 1}={names[c]}" for c in range(NCH)] + ["unitsize=2", ""]
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        z.writestr("version", "2")
        z.writestr("metadata", "\n".join(meta))
        for k, cap in enumerate(captures, 1):
            n = min(s.n for s in cap.signals)
            s16 = np.zeros(n, dtype="<u2")
            for c, s in enumerate(cap.signals):
                if s.nedges or s.l0:
                    s16 |= s.to_bits()[:n].astype("<u2") << c
            z.writestr(f"logic-1-{k}", s16.tobytes())
    return buf.getvalue()


def export_bin(captures: list, rate: float | None = None, chunk: int = 1 << 22) -> bytearray:
    """Raw binary: every sample as a little-endian uint16, bit n = channel n (the sigrok logic
    layout, as Capture.samples16()). Captures are concatenated like export_sr (gaps dropped);
    each contributes min(Signal.n) samples. Built `chunk` samples at a time from the edge lists,
    so the only full-size buffer is the result (2 bytes per sample). `rate` (optional) checks
    that all captures with a .rate use it."""
    if rate is not None and any(getattr(c, "rate", rate) != rate for c in captures):
        raise ValueError("captures use different sample rates")
    lens = [min(s.n for s in cap.signals) for cap in captures]
    out = bytearray(2 * sum(lens))
    s16 = np.frombuffer(out, dtype="<u2")
    off = 0
    for cap, n in zip(captures, lens):
        for a in range(0, n, chunk):
            b = min(n, a + chunk)
            view = s16[off + a:off + b]                     # zero-initialised by bytearray()
            for c, s in enumerate(cap.signals):
                lo = int(np.searchsorted(s.e, a, side="right"))    # edges ≤ a: level at sample a
                hi = int(np.searchsorted(s.e, b, side="left"))     # edges inside (a, b)
                lvl = s.l0 ^ (lo & 1)
                if hi == lo:
                    if lvl:
                        view |= np.uint16(1 << c)
                    continue
                d = np.zeros(b - a, dtype="<u2")
                d[s.e[lo:hi] - a] = 1
                np.cumsum(d, dtype="<u2", out=d)            # parity survives the uint16 wrap-around
                d &= 1
                if lvl:
                    d ^= 1
                d <<= c
                view |= d
        off += n
    return out


def export_vcd(captures: list, names: list[str], rate: float) -> bytes:
    """VCD with real timing: captures are placed at their wall-clock offsets, so gaps
    between continuous-mode captures are preserved."""
    tick_ns = 10
    per = int(round(1e9 / rate / tick_ns))          # VCD ticks per sample
    ids = [chr(33 + c) for c in range(NCH)]
    out = io.StringIO()
    out.write(f"$comment ATK DL16 Plus, {rate / 1e6:g} MS/s, {len(captures)} capture(s) $end\n")
    out.write(f"$timescale {tick_ns} ns $end\n$scope module atk $end\n")
    for c in range(NCH):
        out.write(f"$var wire 1 {ids[c]} {names[c].replace(' ', '_')} $end\n")
    out.write("$upscope $end\n$enddefinitions $end\n")
    t0 = captures[0].t if captures else 0
    last = [None] * NCH
    for cap in captures:
        base = int(round((cap.t - t0) * rate)) * per
        ev: dict[int, list[str]] = {}
        for c, s in enumerate(cap.signals):
            if last[c] != s.l0:
                ev.setdefault(base, []).append(f"{s.l0}{ids[c]}")
            lv = s.after_edge_levels()
            for t, v in zip(s.e.tolist(), lv.tolist()):
                ev.setdefault(base + t * per, []).append(f"{v}{ids[c]}")
            last[c] = int(s.l0 ^ (s.nedges & 1))
        for t in sorted(ev):
            out.write(f"#{t}\n" + "\n".join(ev[t]) + "\n")
    return out.getvalue().encode()


MAX_CSV_ROWS = 20_000_000


def export_samples_csv(captures: list, names: list[str], rate: float) -> bytes:
    """Samples as CSV in the layout ATK-Logic (atk_libsigrok4) writes: a "; …" header, then
    "SystemTime, Time(s), <channels>". One row at the start and one wherever any channel changes
    (a row per sample would be 10 M rows for 500 ms); captures are listed one after another."""
    from datetime import datetime
    out = io.StringIO()
    total = sum(min(s.n for s in c.signals) for c in captures)
    used = [ch for ch in range(NCH) if any(ch in getattr(c, "enabled", range(NCH)) for c in captures)]
    rate_s = f"{rate / 1e6:g} MHz" if rate >= 1e6 else f"{rate / 1e3:g} kHz"
    out.write(f"; CSV, generated by atk (ATK-Logic compatible) on {datetime.now():%Y-%m-%d %H:%M:%S}\n")
    out.write(f"; Channels ({len(used)})\n; ChannelsType: {', '.join('logic' for _ in used)}\n")
    out.write(f"; Sample rate: {rate_s}\n; Sample count: {total}\n; Sampling time: {total / rate:g} s\n")
    out.write("SystemTime, Time(s), " + ", ".join(names[c] for c in used) + "\n")
    rows = 0
    for cap in captures:
        sigs = cap.signals
        n = min(s.n for s in sigs)
        t = np.unique(np.concatenate([[0]] + [sigs[c].e[sigs[c].e < n].astype(np.int64) for c in used]))
        rows += len(t)
        if rows > MAX_CSV_ROWS:
            raise ValueError(f"more than {MAX_CSV_ROWS:,} changes — export fewer captures or VCD")
        lv = np.stack([sigs[c].level_at(t) for c in used], axis=1)
        for k in range(len(t)):
            ts = t[k] / rate
            wall = datetime.fromtimestamp(cap.t + ts).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            out.write(f"{wall}, {ts:.9f}, " + ", ".join(map(str, lv[k])) + "\n")
    return out.getvalue().encode()


def copy_channel(src, n: int, src_shift: int = 0):
    """Signal src as a channel of a capture with n samples: shifted by src_shift samples,
    cut or extended with its last level (for "import a channel from another session")."""
    e = src.e.astype(np.int64) + src_shift
    keep = (e > 0) & (e < n)
    l0 = src.level_at([max(0, -src_shift)])[0] if src_shift < 0 else src.l0
    return Signal(int(l0), e[keep].astype(np.int32), n)


def export_csv(rows: list[tuple]) -> bytes:
    """rows: (capture_id, wall_time, sample, time_s, row, text, value, kind)"""
    out = io.StringIO()
    out.write("capture,wall_time,sample,time_s,decoder,text,value,kind\n")
    for r in rows:
        txt = str(r[5]).replace('"', '""')
        out.write(f'{r[0]},{r[1]:.6f},{r[2]},{r[3]:.9f},{r[4]},"{txt}",'
                  f'{"" if r[6] is None else r[6]},{r[7]}\n')
    return out.getvalue().encode()
