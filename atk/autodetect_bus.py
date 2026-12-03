"""
atk.autodetect_bus — find multi-channel buses among a set of channels (bus mode of the
protocol auto-detection, see docs/autodetect.md).

    from atk import autodetect_bus
    for c in autodetect_bus.detect_buses(signals, rate, channels=list(range(16))):
        print(c["confidence"], c["label"], c["channels"], c["evidence"])
        ann = analysis.run_decoders(signals, rate, [c["decoder"]])   # usable as is

How: every channel inside the window is cut to its first MAX_EDGES edges. Clock candidates
are channels whose rising edges repeat at one period (bursts allowed). For each clock the other
channels are put in relation to it: data lines change at a fixed phase between the sampling
edges (never at a sampling edge), selects only toggle between bursts, and the bit streams sampled
on the clock are checked for the protocol structure (SWD request/ACK/parity, JTAG TAP walk, MDIO
preamble, PS/2 frames). I²C (clock may stretch), Wiegand and UART pairs need no clock candidate.
Results are verified by decoding a window with our own decoders (I²C, SPI, UART) or by the
bit-level checks above; the sigrok route is only the decoder config that is produced.

Candidates (plain dicts, ranked by confidence) follow the contract in docs/autodetect.md:
protocol, label, confidence, channels (role → 0-based index), params, decoder, evidence, preview.
"""
from __future__ import annotations

from math import gcd

import numpy as np

from atk import analysis as A

MAX_EDGES = 200_000         # edges per channel looked at
CHECK_EDGES = 40_000        # clock edges used for the bit-level checks of one bus
MAX_CLOCKS = 8              # clock candidates tried (busiest first)
CLAIM = 0.8                 # a result this good takes its channels out of the later searches

STD_BAUDS = (300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 31250, 38400, 57600, 74880,
             76800, 115200, 128000, 230400, 250000, 256000, 460800, 500000, 576000, 921600,
             1_000_000, 1_500_000, 2_000_000, 3_000_000, 4_000_000, 6_000_000, 12_000_000)


def _n(c: int) -> str:
    return f"CH{c + 1:02d}"


def _hz(f: float) -> str:
    if f >= 999.5e3:
        return f"{f / 1e6:.3g} MHz"
    if f >= 999.5:
        return f"{f / 1e3:.3g} kHz"
    return f"{f:.3g} Hz"


def _roles(ch: dict) -> str:
    return ", ".join(f"{k.upper()} {_n(v)}" for k, v in ch.items())


def _cut(s: str, n: int = 60) -> str:
    return s if len(s) <= n else s[:n - 1] + "…"


def _cand(protocol, label, conf, channels, params, decoder, evidence, preview=None) -> dict:
    out = {"protocol": protocol, "label": label, "confidence": round(float(min(max(conf, 0), 1)), 3),
           "channels": {k: int(v) for k, v in channels.items()}, "params": params,
           "decoder": decoder, "evidence": evidence}
    if preview:
        out["preview"] = _cut(preview)
    return out


# ---------------------------------------------------------------------------
# Channel views
# ---------------------------------------------------------------------------

class _Ch:
    """One channel inside the window [a, b): edges as int64 absolute sample numbers, at most
    MAX_EDGES of them (b is moved to the first edge left out)."""
    __slots__ = ("idx", "e", "l0", "a", "b", "_clock")

    def __init__(self, idx: int, sig: A.Signal, a: int, b: int):
        lo = int(np.searchsorted(sig.e, a, side="left"))
        hi = int(np.searchsorted(sig.e, b, side="left"))
        if hi - lo > MAX_EDGES:
            hi = lo + MAX_EDGES
            b = int(sig.e[hi])
        self.idx, self.a, self.b = idx, a, b
        self.e = sig.e[lo:hi].astype(np.int64)
        self.l0 = int(sig.l0 ^ (lo & 1))                  # level just before a
        self._clock = False                               # cache: False = not computed yet

    def level(self, t) -> np.ndarray:
        """Level at sample(s) t (an edge at t counts)."""
        return (self.l0 ^ (np.searchsorted(self.e, t, side="right") & 1)).astype(np.int8)

    def level_before(self, t: int) -> int:
        return int(self.l0 ^ (int(np.searchsorted(self.e, t, side="left")) & 1))

    def edges(self, a, b) -> np.ndarray:
        return self.e[np.searchsorted(self.e, a, side="left"):np.searchsorted(self.e, b, side="left")]

    def rising(self, a, b) -> np.ndarray:
        lo = int(np.searchsorted(self.e, a, side="left"))
        e = self.edges(a, b)
        return e[(self.l0 ^ (lo & 1)):: 2]

    def falling(self, a, b) -> np.ndarray:
        lo = int(np.searchsorted(self.e, a, side="left"))
        e = self.edges(a, b)
        return e[1 - (self.l0 ^ (lo & 1)):: 2]

    def high_fraction(self, a, b) -> float:
        e = self.edges(a, b)
        if b <= a:
            return float(self.level_before(a))
        l0 = self.level_before(a)
        seg = np.diff(np.concatenate(([a], e, [b])))
        lv = l0 ^ (np.arange(len(seg)) & 1)
        return float(seg[lv == 1].sum() / (b - a))

    def sub(self, a, b) -> A.Signal:
        """The window [a, b) as a Signal starting at sample 0 (for our decoders)."""
        return A.Signal(self.level_before(a), self.edges(a, b) - a, max(1, b - a))


def _periodic(r: np.ndarray, tol: float = 0.05) -> tuple[float, float]:
    """(period, fraction of periods within tol of the median) of rising edges r; the period is
    the mean of the regular ones (sub-sample exact)."""
    if len(r) < 4:
        return 0.0, 0.0
    p = np.diff(r)
    med = float(np.median(p))
    ok = np.abs(p - med) <= tol * med + 1
    if not ok.any():                                 # (median between two far apart values)
        return med, 0.0
    return float(p[ok].mean()), float(ok.mean())


class _Clock:
    """Clock analysis of a channel over its first CHECK_EDGES edges."""

    def __init__(self, ch: _Ch, rate: float):
        self.ch, self.idx = ch, ch.idx
        self.al = {}
        e = ch.e[:CHECK_EDGES]
        self.a = ch.a
        self.end = int(e[-1]) + 1 if len(ch.e) > CHECK_EDGES else ch.b
        self.e = e
        self.r, self.f = ch.rising(self.a, self.end), ch.falling(self.a, self.end)
        p = np.diff(self.r)
        mp = float(np.median(p))
        okp = np.abs(p - mp) <= 0.12 * mp + 1
        self.P = float(p[okp].mean()) if okp.any() else mp      # period, sub-sample exact
        self.reg = float(okp.mean())
        self.freq = rate / self.P
        d = np.diff(e)
        lv = (ch.l0 ^ ((np.arange(len(d)) + 1) & 1)).astype(np.int8)     # level of each pulse
        gaps, med = {}, {}
        for L in (0, 1):
            dl = d[lv == L]
            med[L] = float(np.median(dl)) if len(dl) else 0.0
            gaps[L] = np.nonzero((lv == L) & (d > med[L] + 0.6 * self.P))[0]
        self.idle = None
        if max(len(gaps[0]), len(gaps[1])):
            self.idle = 0 if len(gaps[0]) >= len(gaps[1]) else 1
        act = 1 if self.idle is None else 1 - self.idle
        da = d[lv == act]
        # bit-banged clocks (debug probes) vary a lot pulse to pulse: loose tolerance
        self.act_reg = float(np.mean(np.abs(da - med[act]) <= 0.5 * med[act] + 1)) if len(da) else 0.0
        g = gaps[self.idle] if self.idle is not None else np.zeros(0, np.int64)
        self.bs = np.concatenate(([e[0]], e[g + 1]))               # burst starts (first edge)
        self.be = np.concatenate((e[g], [e[-1]]))                  # burst ends (last edge)
        self.continuous = len(g) <= max(1, len(self.r) // 1000)

    @property
    def ok(self) -> bool:
        return len(self.r) >= 8 and self.P >= 2 and self.reg >= 0.5 and self.act_reg >= 0.6


def _clock(ch: _Ch, rate: float) -> _Clock | None:
    if ch._clock is False:
        c = None
        if len(ch.e) >= 16:
            c = _Clock(ch, rate)
            c = c if c.ok else None
        ch._clock = c
    return ch._clock


def _align(clk: _Clock, x: _Ch, end: int) -> dict | None:
    """Where the edges of x fall between the clock's sampling edges. A data line changes at a
    fixed phase away from the sampling edge; the edge type giving the cleaner picture wins.
    (Cached per clock: several protocol checks ask for the same pair.)"""
    key = (x.idx, int(end))
    if key not in clk.al:
        clk.al[key] = _align_calc(clk, x, end)
    return clk.al[key]


def _align_calc(clk: _Clock, x: _Ch, end: int) -> dict | None:
    lo, hi = clk.e[0], min(end, clk.end, int(clk.e[-1]))
    xe = x.edges(lo, hi)
    if len(xe) < 2:
        return None
    best, per = None, {}
    for name, S in (("r", clk.r), ("f", clk.f)):
        S = S[S < hi]
        if len(S) < 4:
            continue
        k = np.searchsorted(S, xe, side="right")
        ok = (k > 0) & (k < len(S))
        k, t = k[ok], xe[ok]
        prev, nxt = S[k - 1], S[k]
        span = nxt - prev
        inb = span <= 1.6 * clk.P
        t, prev, span = t[inb], prev[inb], span[inb]
        if not len(t):
            res = {"edge": name, "n_in": 0, "good": 0.0, "conc": 0.0, "margin": 0.0, "phase": 0.0}
        else:
            ph = (t - prev) / span
            mg = np.minimum(ph, 1 - ph)
            med = float(np.median(ph))
            res = {"edge": name, "n_in": int(len(t)),
                   "good": float(np.mean((t != prev) & (mg >= 0.12))),
                   "conc": float(np.mean(np.abs(ph - med) <= max(0.22, 1.2 / clk.P))),
                   "margin": float(np.median(mg)), "phase": med}
        res["n"] = int(len(xe))
        per[name] = res
        # cleaner edge wins; on a tie (data half-way between both edges, coarse sampling) the
        # edge after which the data changes late (just after the opposite, launching edge)
        key = (round(res["good"], 2), round(res["margin"], 2), res["phase"] >= 0.5)
        if best is None or key > best_key:
            best, best_key = res, key
    if best is None:
        return None
    return dict(best, per=per)                     # the better edge; per: both edge types


def _is_data(al: dict | None, edge: str | None = None, good: float = 0.9) -> bool:
    """A data line w.r.t. the clock: changes mostly inside bursts, at a fixed phase, never at a
    sampling edge. edge: judge for this sampling edge type instead of the better one."""
    if al and edge:
        al = al["per"].get(edge)
    return bool(al) and al["n_in"] >= 4 and al["n_in"] >= 0.3 * al["n"] and al["good"] >= good \
        and al["conc"] >= 0.75


def _is_periodic(x: _Ch, a: int, b: int) -> bool:
    r = x.rising(a, b)
    if len(r) < 8:
        return False
    _, f = _periodic(r[:4000], 0.03)
    return f >= 0.95


def _runs(bits: np.ndarray, v: int) -> tuple[np.ndarray, np.ndarray]:
    """(start, length) of the runs of value v in bits."""
    m = np.concatenate(([0], (bits == v).astype(np.int8), [0]))
    d = np.diff(m)
    s, e = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
    return s, e - s


# ---------------------------------------------------------------------------
# I²C
# ---------------------------------------------------------------------------

def _find_i2c(chs: dict, free: list[int], rate: float) -> list[dict]:
    out = []
    cand = [chs[c] for c in free if len(chs[c].e) >= 18]
    for scl in cand:
        for sda in cand:
            if sda is scl:
                continue
            r = _check_i2c(scl, sda, rate)
            if r:
                out.append(r)
    return out


def _check_i2c(scl: _Ch, sda: _Ch, rate: float) -> dict | None:
    a = max(scl.a, sda.a)
    end = min(scl.b, sda.b)
    se = scl.edges(a, end)
    if len(se) > CHECK_EDGES:
        end = int(se[CHECK_EDGES])
        se = se[:CHECK_EDGES]
    if len(se) < 18:
        return None
    de = sda.edges(a, end)
    if len(de) < 4 or len(de) > 0.75 * len(se) + 8:
        return None
    scl_hi = scl.level(de) == 1
    if scl_hi.mean() > 0.5:                     # SDA must change while SCL is low
        return None
    after = sda.level(de)
    # START / STOP only from clean SDA edges (no glitch of ≤ 2 samples on either side)
    gap = np.diff(de)
    clean = np.concatenate(([True], gap > 2)) & np.concatenate((gap > 2, [True]))
    starts = de[scl_hi & (after == 0) & clean]
    stops = de[scl_hi & (after == 1) & clean]
    if not len(starts) or not len(stops):
        return None                             # a real bus ends its transfers with a STOP
    # after a STOP the bus is free: SCL stays high until the next START (a free-running clock
    # beside some other line breaks this at once)
    j = np.searchsorted(se, stops, side="right")
    k = np.searchsorted(starts, stops, side="right")
    nxt_scl = np.where(j < len(se), se[np.minimum(j, len(se) - 1)], np.iinfo(np.int64).max)
    nxt_sta = np.where(k < len(starts), starts[np.minimum(k, len(starts) - 1)], np.iinfo(np.int64).max)
    quiet = float(np.mean((nxt_sta < nxt_scl) | (j >= len(se))))
    if quiet < 0.8 or _is_periodic(sda, a, end):
        return None
    # SCL rising edges between a START and the next START/STOP: whole bytes are 9 bits
    rise = scl.rising(a, end)
    ev = np.sort(np.concatenate((starts, stops)))
    k = np.searchsorted(ev, starts, side="right")
    whole = k < len(ev)
    # (the last rising edge is the one before the STOP / repeated START itself)
    nb = np.searchsorted(rise, ev[k[whole]]) - np.searchsorted(rise, starts[whole]) - 1
    q9 = float(np.mean((nb % 9 == 0) & (nb > 0))) if len(nb) else 0.0
    if len(nb) and q9 < 0.5:
        return None
    ann = A.decode_i2c(scl.sub(a, end), sda.sub(a, end))
    bytes_ = [x for x in ann if "val" in x]
    if len(bytes_) < 2:
        return None
    addr = [x for x in bytes_ if x["text"].split(" ")[0] in ("R", "W")]
    nack = sum(x["kind"] == "err" for x in bytes_)        # NACKs other than the end of a read
    if not addr:
        return None
    addrs = sorted({int(x["val"]) >> 1 for x in addr})
    # transactions whose SDA never changes inside (e.g. a select line beside a clock) are no I²C
    if all(x["val"] in (0, 0xFF) for x in bytes_):
        return None
    ack_ratio = 1 - nack / len(bytes_)
    conf = 0.55 + 0.25 * q9 + 0.1 * min(1.0, len(bytes_) / 8) + 0.08 * ack_ratio
    if ack_ratio < 0.5:                         # nobody answers (or no I²C at all)
        conf -= 0.25
    reserved = [ad for ad in addrs if ad < 0x08 or ad > 0x77]
    if len(reserved) == len(addrs):
        return None                             # only general call / reserved addresses: no device
    if reserved:
        conf -= 0.1
    if len(starts) < 2:
        conf = min(conf, 0.75)
    per, _ = _periodic(rise[:2000])
    freq = rate / per if per else 0.0
    chans = {"scl": scl.idx, "sda": sda.idx}
    dec = {"type": "i2c", "name": "I2C", "ch": dict(chans), "fmt": "hex"}
    prev = " ".join(x["text"] for x in bytes_[:20])
    ev_txt = (f"SCL {_n(scl.idx)}, SDA {_n(sda.idx)}: {len(starts)} START, {len(stops)} STOP, "
              f"{len(bytes_)} bytes, {nack} NACK (not ending a read), address{'es' if len(addrs) > 1 else ''} "
              f"{', '.join(f'0x{x:02X}' for x in addrs[:6])}; {q9:.0%} of transfers whole 9-bit bytes, "
              f"SCL idle after {quiet:.0%} of STOPs")
    return _cand("i2c", f"I²C {_hz(freq)}" if freq else "I²C", conf, chans,
                 {"freq_hz": round(freq), "addresses": addrs, "bytes": len(bytes_), "nacks": nack},
                 dec, ev_txt, prev)


# ---------------------------------------------------------------------------
# SPI / QSPI
# ---------------------------------------------------------------------------

def _find_cs(clk: _Clock, x: _Ch, end: int, frames_bs, frames_be) -> dict | None:
    """x as chip select of the clock bursts: never toggles inside a burst, one level during the
    bursts, edges close to the bursts it frames."""
    a = clk.a
    ye = x.edges(a, end)
    nb = len(frames_bs)
    if not 1 <= len(ye) <= 2 * nb + 4:
        return None
    k = np.searchsorted(frames_bs, ye, side="right") - 1
    inside = (k >= 0) & (ye > frames_bs[np.maximum(k, 0)]) & (ye < frames_be[np.maximum(k, 0)])
    if inside.sum() > 0.02 * len(ye):
        return None
    mid = (frames_bs + frames_be) // 2
    lv = x.level(mid)
    act = int(np.bincount(lv, minlength=2).argmax())
    cov = float(np.mean(lv == act))
    # edges into the active level must be followed soon by a burst, edges out of it preceded by one
    after = x.level(ye)
    win = 64 * clk.P
    into, outof = ye[after == act], ye[after != act]
    j = np.searchsorted(clk.e, into)
    ok_in = (j < len(clk.e)) & (clk.e[np.minimum(j, len(clk.e) - 1)] - into <= win)
    j = np.searchsorted(clk.e, outof) - 1
    ok_out = (j >= 0) & (outof - clk.e[np.maximum(j, 0)] <= win)
    near = (int(ok_in.sum()) + int(ok_out.sum())) / len(ye)
    if near < 0.8 or cov < 0.2:
        return None
    return {"ch": x, "active": act, "cov": cov, "near": near}


def _find_spi(clk: _Clock, others: list[_Ch], rate: float) -> list[dict]:
    al = {}
    for x in others:
        end = min(clk.end, x.b)
        al[x.idx] = _align(clk, x, end)
    data = [x for x in others if _is_data(al[x.idx]) and not _is_periodic(x, clk.a, clk.end)]
    if not data:
        return []
    wr = sum(al[x.idx]["n_in"] for x in data if al[x.idx]["edge"] == "r")
    wf = sum(al[x.idx]["n_in"] for x in data if al[x.idx]["edge"] == "f")
    edge = "r" if wr >= wf else "f"
    data = [x for x in others if _is_data(al[x.idx], edge, 0.85) and not _is_periodic(x, clk.a, clk.end)]
    end = min([clk.end] + [x.b for x in data])
    S = clk.r if edge == "r" else clk.f
    S = S[S < end]
    bs, be = clk.bs[clk.bs < end], clk.be[clk.bs < end]
    # chip select among the rest
    rest = [x for x in others if x not in data]
    cs_l = [c for c in (_find_cs(clk, x, end, bs, be) for x in rest) if c]
    cs_l.sort(key=lambda c: (-c["cov"], -c["near"]))
    if not cs_l and (clk.continuous or len(bs) < 2):
        return []                                  # a free-running clock without select: no SPI
    cs = cs_l[0] if cs_l else None
    # CPOL: clock level between bursts / while CS is inactive
    if clk.idle is not None:
        cpol = clk.idle
    elif cs:
        t_in = cs["ch"].edges(clk.a, end)
        cpol = int(clk.ch.level(t_in[:1])[0]) if len(t_in) else 0
    else:
        cpol = 0
    leading = "r" if cpol == 0 else "f"
    cpha = 0 if edge == leading else 1
    mode = cpol * 2 + cpha
    # frames: CS assertions (else clock bursts); sampling edges per frame → word size
    if cs:                                         # segments at the active CS level
        ce = cs["ch"].edges(clk.a, end)
        bnd = np.concatenate(([clk.a], ce, [end]))
        lv = cs["ch"].level_before(clk.a) ^ (np.arange(len(ce) + 1) & 1)
        m = lv == cs["active"]
        fs, fe = bnd[:-1][m], bnd[1:][m]
    else:                                          # transactions: bursts close together
        g = bs[1:] - be[:-1]
        cut = np.nonzero(g > max(3 * float(np.median(g)), 4 * clk.P))[0] + 1 if len(g) else np.zeros(0, int)
        fs = bs[np.concatenate(([0], cut)).astype(int)]
        fe = be[np.concatenate((cut - 1, [len(be) - 1])).astype(int)] + 1
    cnt = np.searchsorted(S, fe) - np.searchsorted(S, fs)
    cnt_b = np.searchsorted(S, be + 1) - np.searchsorted(S, bs)
    inner = cnt[1:-1] if len(cnt) > 2 else cnt
    inner = inner[inner > 0]
    inner_b = cnt_b[1:-1] if len(cnt_b) > 2 else cnt_b
    inner_b = inner_b[inner_b > 0]
    bits = 8
    if len(inner_b):
        vals, num = np.unique(inner_b, return_counts=True)
        m = int(vals[num.argmax()])
        if 4 <= m <= 32 and num.max() >= 0.6 * len(inner_b):
            bits = m
        else:
            g = 0
            for v in (inner if len(inner) else inner_b):
                g = gcd(g, int(v))
            bits = 8 if g % 8 == 0 or not 4 <= g <= 32 else g
    whole = float(np.mean(inner % bits == 0)) if len(inner) else 0.0
    # MOSI / MISO: the line that starts toggling earlier inside the frames is the master's
    def first_pos(x):
        xe = x.edges(clk.a, end)
        pos = []
        for s0, e0 in zip(fs[:200], fe[:200]):
            j = np.searchsorted(xe, s0)
            if j < len(xe) and xe[j] < e0:
                pos.append(int(np.searchsorted(S, xe[j]) - np.searchsorted(S, s0)))
        return float(np.mean(pos)) if pos else 1e9
    data.sort(key=lambda x: (first_pos(x), x.idx))
    if len(data) >= 3:
        return _qspi(clk, data, cs, cpol, cpha, edge, rate, end)
    chans = {"clk": clk.idx, "mosi": data[0].idx}
    if len(data) > 1:
        chans["miso"] = data[1].idx
    if cs:
        chans["cs"] = cs["ch"].idx
    dec = {"type": "spi", "name": "SPI", "ch": dict(chans), "cpol": cpol, "cpha": cpha, "bits": bits,
           "order": "msb", "cs_pol": "low" if (not cs or cs["active"] == 0) else "high", "fmt": "hex"}
    ann = A.decode_spi(clk.ch.sub(clk.a, end), data[0].sub(clk.a, end),
                       data[1].sub(clk.a, end) if len(data) > 1 else None,
                       cs["ch"].sub(clk.a, end) if cs else None, cpol, cpha, bits, True,
                       dec["cs_pol"] == "low")
    words = [x for x in ann if x["row"] == "SPI MOSI"]
    if len(words) < 2:
        return []
    goodness = min(al[x.idx]["per"][edge]["good"] for x in data)
    other = "f" if edge == "r" else "r"
    ambiguous = all(_is_data(al[x.idx], other) and
                    abs(al[x.idx]["per"][other]["margin"] - al[x.idx]["per"][edge]["margin"]) < 0.05
                    for x in data)
    conf = 0.55
    conf += 0.15 if cs and cs["cov"] >= 0.9 else (0.05 if cs else 0)
    conf += 0.1 * whole if cs else 0.05 * float(np.mean(inner_b % bits == 0) if len(inner_b) else 0)
    conf += 0.05 if len(data) > 1 else 0
    conf += 0.05 if len(words) >= 16 else 0
    conf += 0.05 if goodness >= 0.98 else 0
    if not cs and bits not in (8, 16, 32):
        conf -= 0.1
    if ambiguous:
        conf -= 0.2
    rows = {}
    for x in ann:
        rows.setdefault(x["row"], []).append(x["text"])
    prev = " | ".join(f"{k.split()[-1]} " + " ".join(v[:12]) for k, v in rows.items())
    label = f"SPI mode {mode}, {bits} bit, {_hz(clk.freq)}"
    if cs:
        label += f", CS active {'low' if cs['active'] == 0 else 'high'}"
    evid = (f"{_roles(chans)}; {len(words)} words in {len(fs)} {'CS frames' if cs else 'bursts'}, "
            f"data stable at {'rising' if edge == 'r' else 'falling'} edges ({goodness:.0%})"
            + ("; CPHA uncertain: data changes half-way between the edges (sample faster)" if ambiguous else ""))
    if cs:
        evid += f"; CS frames {cs['cov']:.0%} of bursts"
        if len(cs_l) > 1:
            evid += f"; other select candidates: {', '.join(_n(c['ch'].idx) for c in cs_l[1:4])}"
    params = {"cpol": cpol, "cpha": cpha, "mode": mode, "bits": bits, "order": "msb",
              "freq_hz": round(clk.freq), "cs_active_low": (cs["active"] == 0) if cs else None}
    return [_cand("spi", label, conf, chans, params, dec, evid, prev)]


def _qspi(clk, data, cs, cpol, cpha, edge, rate, end) -> list[dict]:
    io = sorted(data[:4], key=lambda x: x.idx)
    chans = {"clk": clk.idx}
    for j, x in enumerate(io):
        chans[f"io{j}"] = x.idx
    if cs:
        chans["cs"] = cs["ch"].idx
    mode = cpol * 2 + cpha
    opts = {"cpol": cpol, "cpha": cpha, "cs_polarity": "active-low" if not cs or cs["active"] == 0 else "active-high",
            "bitorder": "msb-first", "wordsize": 8}
    dec = {"type": "sigrok", "name": "QSPI", "ids": ["qspi"], "ch": dict(chans), "options": opts}
    conf = 0.6 + (0.1 if cs else 0) + (0.05 if len(io) == 4 else 0)
    evid = (f"{_roles(chans)}; {len(io)} data lines change together, stable at "
            f"{'rising' if edge == 'r' else 'falling'} edges; IO order assumed by channel number")
    return [_cand("qspi", f"{'Quad' if len(io) == 4 else 'Multi-line'} SPI mode {mode}, {_hz(clk.freq)}",
                  conf, chans, {"cpol": cpol, "cpha": cpha, "mode": mode, "lines": len(io),
                                "freq_hz": round(clk.freq)}, dec, evid)]


# ---------------------------------------------------------------------------
# I²S / TDM
# ---------------------------------------------------------------------------

def _find_i2s(clk: _Clock, others: list[_Ch], rate: float) -> list[dict]:
    if not clk.continuous or clk.reg < 0.95:
        return []
    out = []
    al = {x.idx: _align(clk, x, min(clk.end, x.b)) for x in others}
    ws_l = []
    for x in others:
        r = x.rising(clk.a, min(clk.end, x.b))
        if len(r) < 4 or not al[x.idx] or al[x.idx]["good"] < 0.9:
            continue
        per, f = _periodic(r, 0.01)
        nbit = per / clk.P
        N = int(round(nbit))
        if f < 0.9 or N < 8 or N > 1024 or abs(nbit - N) > 0.02 * N:
            continue
        hi = np.diff(x.edges(clk.a, min(clk.end, x.b)))
        lv = x.level(x.edges(clk.a, min(clk.end, x.b)))[:-1]
        wh = float(np.median(hi[lv == 1])) / clk.P if (lv == 1).any() else 0
        ws_l.append((x, N, wh))
    for x, N, wh in ws_l:
        edge = al[x.idx]["edge"]
        sds = [y for y in others if y is not x and _is_data(al[y.idx], edge, 0.85)
               and not _is_periodic(y, clk.a, min(clk.end, y.b))]
        # the transmitter launches WS and SD on the same clock edge: similar phase
        ph_ws = al[x.idx]["per"][edge]["phase"]
        tol = max(0.2, 1.5 / clk.P)
        sds = [y for y in sds if abs(al[y.idx]["per"][edge]["phase"] - ph_ws) <= tol]
        sds.sort(key=lambda y: (-al[y.idx]["per"][edge]["good"], -al[y.idx]["per"][edge]["n_in"]))
        if not sds:
            continue
        fs = clk.freq / N
        tdm = abs(wh - N / 2) > 1.5                # I²S: WS exactly half the frame
        if not tdm and N not in (16, 24, 32, 48, 64, 128):
            continue
        if tdm and (N % 16 or N > 1024 or not (0.5 <= wh <= N / 4)):
            continue                               # TDM: short frame sync (1 bit … one slot)
        for sd in sds[:2]:
            q = al[sd.idx]["per"][edge]
            adj = (0.1 if q["n_in"] >= 32 else 0) - 0.3 * (1 - q["good"])
            if tdm:
                slots = 8 if N % 8 == 0 and N // 8 in (16, 24, 32) else max(1, N // 32 if N % 32 == 0 else N // 16)
                bps = N // slots
                chans = {"clock": clk.idx, "frame": x.idx, "data": sd.idx}
                dec = {"type": "sigrok", "name": "TDM", "ids": ["tdm_audio"], "ch": dict(chans),
                       "options": {"bps": bps, "channels": slots,
                                   "edge": "rising" if edge == "r" else "falling"}}
                conf = 0.75 + adj
                out.append(_cand("tdm", f"TDM {N} bit/frame, {fs / 1e3:.4g} kHz", conf, chans,
                                 {"frame_bits": N, "slots": slots, "bits": bps, "fs_hz": round(fs),
                                  "bclk_hz": round(clk.freq), "sync_bits": round(wh)},
                                 dec, f"{_roles(chans)}; frame sync every {N} clocks, {wh:.0f} clock(s) "
                                      f"wide; data stable at {'rising' if edge == 'r' else 'falling'} edges; "
                                      f"slot split {slots}×{bps} assumed"))
            else:
                chans = {"sck": clk.idx, "ws": x.idx, "sd": sd.idx}
                dec = {"type": "sigrok", "name": "I2S", "ids": ["i2s"], "ch": dict(chans), "options": {}}
                conf = 0.82 + adj - (0.15 if edge != "r" else 0)
                out.append(_cand("i2s", f"I²S {fs / 1e3:.4g} kHz, 2×{N // 2} bit", conf, chans,
                                 {"bits": N // 2, "frame_bits": N, "fs_hz": round(fs), "bclk_hz": round(clk.freq)},
                                 dec, f"{_roles(chans)}; WS period {N} clocks at {wh / N:.0%} duty, "
                                      f"data stable at {'rising' if edge == 'r' else 'falling'} edges"))
    return out


# ---------------------------------------------------------------------------
# SWD
# ---------------------------------------------------------------------------

def _swd_parse(b: np.ndarray) -> dict:
    n = len(b)
    if n < 60:
        return {"ok": 0}
    bi = b.astype(np.int16)
    m = n - 46
    i = np.arange(max(0, m))
    req = (bi[i] == 1) & (bi[i + 6] == 0) & (bi[i + 7] == 1) & \
        ((bi[i + 1] ^ bi[i + 2] ^ bi[i + 3] ^ bi[i + 4]) == bi[i + 5])
    ack = bi[i + 9] * 1 + bi[i + 10] * 2 + bi[i + 11] * 4
    cand = np.nonzero(req & ((ack == 1) | (ack == 2) | (ack == 4)))[0]
    rs, rl = _runs(b, 1)
    resets = rs[rl >= 50]
    reset_end = (rs + rl)[rl >= 50]
    ones = np.concatenate(([0], np.cumsum(bi)))
    pat = np.array([(0xE79E >> k) & 1 for k in range(16)], np.int16)
    sw = 0
    for s in reset_end[:50]:
        if s + 16 <= n and np.array_equal(bi[s:s + 16], pat):
            sw += 1
    ok = waitf = chained = 0
    pos, last = -1, None
    rp = 0
    for c in cand:
        c = int(c)
        if c < pos:
            continue
        while rp < len(reset_end) and reset_end[rp] <= c:
            last = int(reset_end[rp])
            rp += 1
        a = int(ack[c])
        if a == 1:
            rnw = bi[c + 2]
            d0 = c + 12 if rnw else c + 13
            if (int(bi[d0:d0 + 32].sum()) & 1) != bi[d0 + 32]:
                continue
            ok += 1
            end = c + 46
        else:
            waitf += 1
            end = c + 13
        # back to back: only a few idle zeros since the previous packet / line reset
        if last is not None and c - last <= 16 and ones[c] - ones[last] == 0:
            chained += 1
        pos = last = end
    return {"ok": ok, "wait": waitf, "chained": chained, "resets": int(len(resets)), "switch": sw}


def _find_swd(clk: _Clock, others: list[_Ch], rate: float) -> list[dict]:
    out = []
    for x in others:
        end = min(clk.end, x.b)
        r = clk.r[clk.r < end]
        if len(r) < 60:
            continue
        b = x.level(r)
        st = _swd_parse(b)
        pk = st["ok"] + st.get("wait", 0)
        if st["ok"] < 3 or st["ok"] < 0.3 * pk or _is_periodic(x, clk.a, end):
            continue
        chain = st["chained"] / pk
        if chain < 0.6:
            continue
        conf = 0.6 + 0.25 * chain + (0.08 if st["resets"] else 0) + (0.04 if st["switch"] else 0) \
            + (0.03 if st["ok"] >= 8 else 0)
        chans = {"swclk": clk.idx, "swdio": x.idx}
        dec = {"type": "sigrok", "name": "SWD", "ids": ["swd"], "ch": dict(chans),
               "options": {"strict_start": "no"}}
        out.append(_cand("swd", f"SWD {_hz(clk.freq)}", conf, chans, {"freq_hz": round(clk.freq)}, dec,
                         f"{_roles(chans)}; {st['ok']} OK transfers with data parity, {st['wait']} WAIT/FAULT, "
                         f"{st['chained']} back to back; {st['resets']} line resets"
                         + (", JTAG-to-SWD switch" if st["switch"] else "")))
    return out


# ---------------------------------------------------------------------------
# JTAG
# ---------------------------------------------------------------------------

# TAP states 0..15 and next state for TMS 0 / 1
_TLR, _RTI, _SELDR, _CAPDR, _SHDR, _EX1DR, _PADR, _EX2DR, _UPDR, \
    _SELIR, _CAPIR, _SHIR, _EX1IR, _PAIR, _EX2IR, _UPIR = range(16)
_TAP = [(_RTI, _TLR), (_RTI, _SELDR), (_CAPDR, _SELIR), (_SHDR, _EX1DR), (_SHDR, _EX1DR),
        (_PADR, _UPDR), (_PADR, _EX2DR), (_SHDR, _UPDR), (_RTI, _SELDR),
        (_CAPIR, _TLR), (_SHIR, _EX1IR), (_SHIR, _EX1IR), (_PAIR, _UPIR), (_PAIR, _EX2IR),
        (_SHIR, _UPIR), (_RTI, _SELDR)]


def _tap_walk(tms: np.ndarray, start: int) -> np.ndarray:
    """TAP state during every clock from `start` (Test-Logic-Reset there)."""
    st = np.full(len(tms), -1, np.int8)
    s = _TLR
    tl = tms.tolist()
    for i in range(start, len(tl)):
        st[i] = s
        s = _TAP[s][tl[i]]
    return st


def _find_jtag(clk: _Clock, others: list[_Ch], rate: float) -> list[dict]:
    out = []
    end0 = min([clk.end] + [x.b for x in others]) if others else clk.end
    r = clk.r[clk.r < end0][:20000]
    if len(r) < 40:
        return []
    for tms_ch in others:
        if _is_periodic(tms_ch, int(r[0]), int(r[-1])):
            continue
        b = tms_ch.level(r)
        rs, rl = _runs(b, 1)
        long_ = rs[rl >= 5]
        if not len(long_) or b.mean() > 0.6:
            continue
        st = _tap_walk(b, int(long_[0]))
        v = st[st >= 0]
        if len(v) < 30:
            continue
        stable = float(np.isin(v, (_TLR, _RTI, _SHDR, _SHIR, _PADR, _PAIR)).mean())
        shift = (st == _SHDR) | (st == _SHIR)
        ss, sl = _runs(shift.astype(np.int8), 1)
        sessions = int((sl >= 4).sum())
        if stable < 0.7 or sessions < 2:
            continue
        # TDI / TDO: lines that change inside the shift sessions; TDO shifts out ...01 in Shift-IR
        ir_s, ir_l = _runs((st == _SHIR).astype(np.int8), 1)
        lines = []
        for x in others:
            if x is tms_ch:
                continue
            xe = x.edges(int(r[0]), int(r[-1]))
            if len(xe) < 2:
                continue
            k = np.searchsorted(r, xe)                        # clock index each edge precedes
            k = np.clip(k, 0, len(r) - 1)
            near = shift[k] | shift[np.maximum(k - 1, 0)]
            frac = float(near.mean())
            if frac < 0.8:
                continue
            xb = x.level(r)
            irok = [xb[s0] == 1 and xb[s0 + 1] == 0 for s0, l0 in zip(ir_s, ir_l) if l0 >= 2]
            lines.append((x, frac, float(np.mean(irok)) if irok else 0.0, len(irok)))
        if not lines:
            continue
        lines.sort(key=lambda t: (-t[2], t[0].idx))
        tdo = lines[0] if lines[0][2] >= 0.9 else None
        rest = [t for t in lines if t is not tdo]
        tdi = rest[0] if rest else None
        if tdo is None and len(rest) >= 2:              # no IR capture seen: guess by channel order
            tdi, tdo = rest[0], rest[1]
        chans = {"tck": clk.idx, "tms": tms_ch.idx}
        if tdi:
            chans["tdi"] = tdi[0].idx
        if tdo:
            chans["tdo"] = tdo[0].idx
        conf = 0.6 + 0.2 * min(1.0, (stable - 0.7) / 0.25) + 0.05 * min(1.0, sessions / 4)
        conf += 0.1 if (tdo and tdo[2] >= 0.9) else 0
        dec = None
        if tdi and tdo:
            dec = {"type": "sigrok", "name": "JTAG", "ids": ["jtag"], "ch": dict(chans), "options": {}}
        else:
            conf = min(conf, 0.65)
        evid = (f"{_roles(chans)}; TAP reset (≥5 × TMS=1), {sessions} shift scans, "
                f"{stable:.0%} of clocks in stable TAP states")
        if tdo and tdo[3]:
            evid += f"; TDO shifts out the IR capture …01 in {tdo[2]:.0%} of {tdo[3]} IR scans"
        out.append(_cand("jtag", f"JTAG {_hz(clk.freq)}", conf, chans, {"freq_hz": round(clk.freq),
                         "scans": sessions}, dec, evid))
    return out


# ---------------------------------------------------------------------------
# MDIO
# ---------------------------------------------------------------------------

def _find_mdio(clk: _Clock, others: list[_Ch], rate: float) -> list[dict]:
    out = []
    for x in others:
        end = min(clk.end, x.b)
        r = clk.r[clk.r < end]
        if len(r) < 64:
            continue
        al = _align(clk, x, end)                        # MDIO is stable at rising MDC edges
        if not al or al["n_in"] < 4 or al["good"] < 0.9 or al["n_in"] < 0.5 * al["n"] \
                or _is_periodic(x, clk.a, end):
            continue
        b = x.level(r).astype(np.int16)
        rs, rl = _runs(b, 1)
        st = (rs + rl)[(rl >= 32) & (rs + rl + 32 <= len(b))]
        frames, c45, phys, regs = 0, 0, set(), set()
        for s in st:
            s = int(s)
            if b[s] != 0:
                continue
            if b[s + 1] == 1:                            # clause 22: ST = 01
                op = (int(b[s + 2]), int(b[s + 3]))
                if op not in ((1, 0), (0, 1)):
                    continue
                if op == (0, 1) and (b[s + 14], b[s + 15]) != (1, 0):
                    continue
                if op == (1, 0) and b[s + 15] != 0:
                    continue
                phys.add(int("".join(map(str, b[s + 4:s + 9])), 2))
                regs.add(int("".join(map(str, b[s + 9:s + 14])), 2))
                frames += 1
            elif b[s + 1] == 0:                          # clause 45: ST = 00, OP 00 address / 01 write
                op = (int(b[s + 2]), int(b[s + 3]))     # need TA = 10
                if op in ((0, 0), (0, 1)) and (b[s + 14], b[s + 15]) != (1, 0):
                    continue
                if op in ((1, 0), (1, 1)) and b[s + 15] != 0:
                    continue
                if not b[s + 2:s + 14].any() and not b[s + 16:s + 32].any():
                    continue                             # nothing but zeros after the ones
                c45 += 1
        total = frames + c45
        if total < 2:
            continue
        conf = 0.8 + 0.1 * min(1.0, total / 4) + (0.05 if frames >= total * 0.9 else 0)
        chans = {"mdc": clk.idx, "mdio": x.idx}
        dec = {"type": "sigrok", "name": "MDIO", "ids": ["mdio"], "ch": dict(chans), "options": {}}
        out.append(_cand("mdio", f"MDIO {_hz(clk.freq)}", conf, chans,
                         {"freq_hz": round(clk.freq), "phy_addresses": sorted(phys), "clause45": c45},
                         dec, f"{_roles(chans)}; {total} frames with 32-bit preamble ({c45} clause 45), "
                              f"PHY {', '.join(map(str, sorted(phys)[:6])) or '-'}, "
                              f"registers {', '.join(map(str, sorted(regs)[:8]))}"))
    return out


# ---------------------------------------------------------------------------
# PS/2
# ---------------------------------------------------------------------------

def _find_ps2(clk: _Clock, others: list[_Ch], rate: float) -> list[dict]:
    if not 5e3 <= clk.freq <= 25e3 or clk.idle != 1:
        return []
    out = []
    for x in others:
        end = min(clk.end, x.b)
        f = clk.f[clk.f < end]
        if len(f) < 22 or x.high_fraction(clk.a, end) < 0.5 or _is_periodic(x, clk.a, end):
            continue
        b = x.level(f).astype(np.int16)
        cut = np.nonzero(np.diff(f) > 2.5 * clk.P)[0] + 1
        starts = np.concatenate(([0], cut))
        ends = np.concatenate((cut, [len(f)]))
        good = bad = host = 0
        vals = []
        for s, e in zip(starts, ends):
            ln = e - s
            if ln == 11:
                fr = b[s:e]
                if fr[0] == 0 and fr[10] == 1 and int(fr[1:10].sum()) % 2 == 1:
                    good += 1
                    vals.append(int(np.dot(fr[1:9], 1 << np.arange(8))))
                else:
                    bad += 1
            elif ln == 12:
                host += 1
            else:
                bad += 1
        if good < 2 or good < 2 * bad:
            continue
        conf = 0.75 + 0.15 * good / (good + bad) + (0.05 if good >= 8 else 0)
        chans = {"clk": clk.idx, "data": x.idx}
        dec = {"type": "sigrok", "name": "PS/2", "ids": ["ps2"], "ch": dict(chans), "options": {}}
        out.append(_cand("ps2", f"PS/2 {_hz(clk.freq)}", conf, chans, {"freq_hz": round(clk.freq)}, dec,
                         f"{_roles(chans)}; {good} device frames (start, odd parity, stop OK), {bad} bad, "
                         f"{host} host frames", " ".join(f"{v:02X}" for v in vals[:20])))
    return out


# ---------------------------------------------------------------------------
# Wiegand
# ---------------------------------------------------------------------------

def _pulses_low(x: _Ch, a: int, b: int):
    e = x.edges(a, b)
    lv = x.level(e)
    fall = e[lv == 0]
    rise = e[lv == 1]
    if not len(fall):
        return fall, fall
    rise = rise[rise > fall[0]]
    k = min(len(fall), len(rise))
    return fall[:k], rise[:k] - fall[:k]


def _find_wiegand(chs: dict, free: list[int], rate: float) -> list[dict]:
    cand = []
    for c in free:
        x = chs[c]
        if not 8 <= len(x.e) <= 20000 or x.high_fraction(x.a, x.b) < 0.9:
            continue
        s, w = _pulses_low(x, x.a, x.b)
        if len(w) < 4:
            continue
        wu = w / rate * 1e6
        if np.median(wu) < 5 or np.median(wu) > 500 or w.max() > 3 * max(1, w.min()):
            continue
        cand.append((x, s, w))
    out = []
    for i, (x0, s0, w0) in enumerate(cand):
        for x1, s1, w1 in cand[i + 1:]:
            t = np.concatenate((s0, s1))
            v = np.concatenate((np.zeros(len(s0), np.int8), np.ones(len(s1), np.int8)))
            w = np.concatenate((w0, w1))
            o = np.argsort(t)
            t, v, w = t[o], v[o], w[o]
            if np.any(t[1:] < t[:-1] + w[:-1]):          # both low at once: no Wiegand
                continue
            iv = np.diff(t)
            med_w = float(np.median(w))
            small = iv[iv < 20 * np.median(iv)]
            bit_iv = float(np.median(small)) if len(small) else 0
            if bit_iv < 4 * med_w:
                continue
            cut = np.nonzero(iv > 8 * bit_iv)[0] + 1
            frames = np.split(v, cut)
            frames = [f for f in frames if len(f) >= 4]
            if len(frames) < 2:
                continue
            lens = sorted({len(f) for f in frames})

            def parity_ok(f):                       # W26 / W34: even parity first half, odd second
                h = len(f) // 2
                return len(f) in (26, 34) and int(f[:h].sum()) % 2 == 0 and int(f[h:].sum()) % 2 == 1
            par = sum(parity_ok(f) for f in frames)
            par_sw = sum(parity_ok(1 - f) for f in frames)
            d0, d1 = x0, x1
            if par_sw > par:                        # D0 / D1 the other way round
                d0, d1, frames, par = x1, x0, [1 - f for f in frames], par_sw
            conf = 0.75 + (0.1 if len(lens) == 1 and lens[0] in (26, 32, 34, 35, 37) else 0) \
                + (0.1 if par and par == sum(len(f) in (26, 34) for f in frames) else 0)
            chans = {"d0": d0.idx, "d1": d1.idx}
            bw = next((m for m in (1, 2, 4, 8, 16, 32) if m * 1e-3 * rate > 1.5 * bit_iv), 32)
            dec = {"type": "sigrok", "name": "Wiegand", "ids": ["wiegand"], "ch": dict(chans),
                   "options": {"active": "low", "bitwidth_ms": bw}}
            nb = "/".join(map(str, lens))
            out.append(_cand("wiegand", f"Wiegand {nb} bit", conf, chans,
                             {"bits": lens[0] if len(lens) == 1 else lens, "pulse_us": round(med_w / rate * 1e6, 1),
                              "interval_ms": round(bit_iv / rate * 1e3, 3)}, dec,
                             f"{_roles(chans)}; {len(frames)} frames of {nb} bits, pulses "
                             f"{med_w / rate * 1e6:.0f} µs every {bit_iv / rate * 1e3:.2f} ms, never both low"
                             + (f"; {par} with valid parity (fixes D0/D1)" if par else "; D0/D1 order unknown"),
                             " ".join("".join(map(str, f.tolist())) for f in frames[:2])))
    return out


# ---------------------------------------------------------------------------
# UART pair
# ---------------------------------------------------------------------------

def _uart_guess(x: _Ch, rate: float) -> dict | None:
    """Baud / polarity / format of a UART line by its bit grid, verified with decode_uart on
    the first few thousand edges."""
    e = x.e[:6000]
    if len(e) < 10:
        return None
    end = int(e[-1]) + 1 if len(x.e) > 6000 else x.b
    d = np.diff(e)
    d = d[d >= 2]
    if len(d) < 6:
        return None
    m = float(np.percentile(d, 5))
    small = d[d < 1.5 * m]
    bit = float(small.mean()) if len(small) else m
    k = np.round(d / bit)
    use = (k >= 1) & (k <= 10)
    if use.sum() < 6:
        return None
    if np.mean(np.abs(d[use] - k[use] * bit) <= 0.25 * bit) < 0.9:
        return None                                    # pulses are no multiples of one bit
    bit = float(d[use].sum() / k[use].sum())
    baud = rate / bit
    std = min(STD_BAUDS, key=lambda s: abs(s - baud) / s)
    if abs(std - baud) / std <= 0.03:
        baud = std
    else:
        baud = int(round(baud))
    hf = x.high_fraction(x.a, end)
    invert = hf < 0.5
    vend = int(x.e[1500]) if len(x.e) > 1500 else end      # decode_uart loops per frame: keep it short
    sub = x.sub(x.a, vend)
    best = None
    for db, par in ((8, "none"), (8, "even"), (8, "odd"), (7, "even")):
        ann = A.decode_uart(sub, rate, int(baud), db, par, 1, invert)
        if len(ann) < 2:
            continue
        err = sum(a["kind"] == "err" for a in ann) / len(ann)
        if best is None or err < best[0] - 1e-9:
            best = (err, db, par, ann)
        if err == 0:
            break
    if best is None or best[0] > 0.05:
        return None
    err, db, par, ann = best
    if all(a["val"] == (1 << db) - 1 for a in ann):
        return None                                    # lone start bits only (e.g. Wiegand pulses)
    return {"baud": int(baud), "data_bits": db, "parity": par, "invert": invert, "frames": len(ann),
            "err": err, "ann": ann}


def _find_uart_pairs(chs: dict, free: list[int], rate: float) -> list[dict]:
    g = {}
    for c in free:
        x = chs[c]
        if len(x.e) < 10:
            continue
        clk = _clock(x, rate)
        if clk is not None and clk.reg >= 0.9 and clk.continuous:
            continue                                   # a plain clock
        u = _uart_guess(x, rate)
        if u:
            g[c] = u
    out = []
    keys = sorted(g)
    for i, c0 in enumerate(keys):
        for c1 in keys[i + 1:]:
            u0, u1 = g[c0], g[c1]
            if (abs(u0["baud"] - u1["baud"]) > 0.02 * u0["baud"] or u0["data_bits"] != u1["data_bits"]
                    or u0["parity"] != u1["parity"] or u0["invert"] != u1["invert"]):
                continue
            chans = {"rx": c1, "tx": c0}
            text = all(32 <= a["val"] < 127 or a["val"] in (9, 10, 13) for a in u0["ann"] + u1["ann"])
            p = {"N": "none", "E": "even", "O": "odd"}
            pc = {v: k for k, v in p.items()}[u0["parity"]]
            fmt = f"{u0['data_bits']}{pc}1"
            dec = {"type": "uart", "name": "UART", "ch": dict(chans), "baud": u0["baud"],
                   "data_bits": u0["data_bits"], "parity": u0["parity"], "stop_bits": 1,
                   "invert": u0["invert"], "fmt": "ascii" if text else "hex"}
            err = max(u0["err"], u1["err"])
            nfr = min(u0["frames"], u1["frames"])
            conf = 0.75 + 0.1 * min(1.0, nfr / 16) + (0.07 if err == 0 else 0)
            prev = "TX " + ("".join(a["text"] for a in u0["ann"][:40]) if text
                            else " ".join(f"{a['val']:02X}" for a in u0["ann"][:20]))
            out.append(_cand("uart", f"UART {u0['baud']} {fmt} (RX+TX)", conf, chans,
                             {"baud": u0["baud"], "data_bits": u0["data_bits"], "parity": u0["parity"],
                              "stop_bits": 1, "invert": u0["invert"]}, dec,
                             f"RX {_n(c1)}, TX {_n(c0)} (direction unknown); same settings on both, "
                             f"{u0['frames']} + {u1['frames']} frames, {err:.0%} framing/parity errors", prev))
    return out


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def detect_buses(signals: list, rate: float, channels: list[int], start: int = 0,
                 end: int | None = None) -> list[dict]:
    """Bus candidates among `channels` (0-based) in the sample window [start, end), ranked by
    confidence. Each candidate claims its channels with roles; a result with confidence ≥ 0.8
    takes its channels out of the searches that follow (I²C → clocked buses → SPI → Wiegand →
    UART pairs)."""
    channels = [int(c) for c in dict.fromkeys(channels) if 0 <= int(c) < len(signals)]
    if len(channels) < 2:
        return []
    rate = float(rate)
    n = min(signals[c].n for c in channels)
    a = max(0, int(start))
    b = n if end is None else max(a, min(n, int(end)))
    if b - a < 16:
        return []
    chs = {c: _Ch(c, signals[c], a, b) for c in channels}
    active = [c for c in channels if len(chs[c].e) >= 2]
    if len(active) < 2:
        return []
    out: list[dict] = []
    claimed: set[int] = set()
    clocked: set[int] = set()                     # channels of a likely clocked bus: no UART / Wiegand

    def take(found):
        out.extend(found)
        for f in sorted(found, key=lambda f: -f["confidence"]):
            if f["confidence"] >= CLAIM and not (set(f["channels"].values()) & claimed):
                claimed.update(f["channels"].values())
            if f["confidence"] >= 0.7:
                clocked.update(f["channels"].values())

    take(_find_i2c(chs, active, rate))
    clocks = [c for c in (_clock(chs[i], rate) for i in active) if c]
    clocks.sort(key=lambda c: -len(c.e))
    for clk in clocks[:MAX_CLOCKS]:
        if clk.idx in claimed:
            continue
        others = [chs[i] for i in active if i != clk.idx and i not in claimed]
        if not others:
            continue
        found = []
        for f in (_find_swd, _find_mdio, _find_jtag, _find_ps2, _find_i2s):
            found += f(clk, others, rate)
        if not any(f["confidence"] >= CLAIM for f in found):
            found += _find_spi(clk, others, rate)
        take(found)
    take(_find_wiegand(chs, [c for c in active if c not in claimed | clocked], rate))
    take(_find_uart_pairs(chs, [c for c in active if c not in claimed | clocked], rate))
    # one entry per protocol + channel assignment
    best: dict = {}
    for c in out:
        key = (c["protocol"], tuple(sorted(c["channels"].items())))
        if key not in best or c["confidence"] > best[key]["confidence"]:
            best[key] = c
    return sorted(best.values(), key=lambda c: -c["confidence"])
