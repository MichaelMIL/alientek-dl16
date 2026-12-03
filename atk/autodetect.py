"""
atk.autodetect — which protocol is on a pin, with which settings (pin mode).

    from atk import autodetect
    r = autodetect.detect(signals, rate)                  # all channels, buses via autodetect_bus
    r["best"]       → [{"protocol": "uart", "label": "UART 115200 8N1", "decoder": {...}, ...}]
    autodetect.detect_channel(signals[2], rate, 2)        # ranked candidates for one pin

Detection is heuristic: timing features (bit grid, pulse widths, idle level, periodicity) give
candidate settings, which are then verified by decoding a sub-window — with our own decoders or
small checks here (UART frames, LIN checksums, NEC/RC5/SIRC frames, AM230x checksum, USB PD
start-of-packet). Each candidate's `decoder` is a run_decoders() config (own type, or "sigrok"
for protocols without an own decoder); the sigrok route itself is never run here.
See docs/autodetect.md for the candidate format.
"""
from __future__ import annotations

import math, time
from bisect import bisect_left

import numpy as np

from atk.analysis import Signal, decode_can, decode_onewire, decode_ws2812

MAX_EDGES = 200_000          # edges looked at per channel
SUB_EDGES = 6_000            # edges used to verify with a decoder

STD_BAUDS = (300, 600, 1200, 1800, 2400, 4800, 9600, 14400, 19200, 28800, 31250, 38400, 56000,
             57600, 74880, 76800, 100000, 115200, 128000, 153600, 230400, 250000, 256000, 460800,
             500000, 576000, 921600, 1000000, 1152000, 1500000, 2000000, 2500000, 3000000,
             3500000, 4000000, 5000000, 6000000, 8000000, 10000000, 12000000)
CAN_RATES = (10_000, 20_000, 33_333, 47_619, 50_000, 62_500, 83_333, 95_238, 100_000, 125_000,
             250_000, 500_000, 800_000, 1_000_000)


def _chn(c) -> str:
    return f"CH{int(c) + 1:02d}"


def _sig(x: float, digits: int = 4) -> int:
    """x rounded to `digits` significant digits."""
    return int(round(x, -int(math.floor(math.log10(abs(x)))) + digits - 1)) if x else 0


def _snap(x: float, table, tol: float):
    b = min(table, key=lambda v: abs(v / x - 1))
    return b if abs(b / x - 1) <= tol else None


def _conf(ok: int, bad: int = 0, good: int = 20) -> float:
    """Confidence from verified frames `ok` and bad ones: 2 clean frames ≈ 0.7, `good` ≈ 0.98,
    minus 2.5 × the error rate."""
    if ok < 1:
        return 0.0
    c = 0.62 + 0.36 * min(1.0, math.log(ok) / math.log(good)) - 2.5 * bad / (ok + bad)
    if ok < 2:
        c = min(c, 0.6)
    return round(float(np.clip(c, 0, 0.99)), 2)


def _fmt_hz(f: float) -> str:
    for d, u in ((1e6, "MHz"), (1e3, "kHz")):
        if f >= d:
            return f"{f / d:.4g} {u}"
    return f"{f:.4g} Hz"


def _fmt_s(s: float) -> str:
    for d, u in ((1, "s"), (1e-3, "ms"), (1e-6, "µs")):
        if s >= d:
            return f"{s / d:.3g} {u}"
    return f"{s * 1e9:.3g} ns"


def _preview(vals, limit: int = 60) -> tuple[str, str]:
    """(text, fmt): ASCII if the bytes are mostly printable, else hex."""
    vals = [int(v) for v in vals]
    if not vals:
        return "", "hex"
    pr = sum(32 <= v < 127 or v in (9, 10, 13) for v in vals) / len(vals)
    if pr >= 0.9:
        s = "".join(chr(v) if 32 <= v < 127 else {9: "\\t", 10: "\\n", 13: "\\r"}.get(v, "·") for v in vals)
        fmt = "ascii"
    else:
        s, fmt = " ".join(f"{v:02X}" for v in vals), "hex"
    return (s[:limit - 1] + "…" if len(s) > limit else s), fmt


def _cand(protocol, label, conf, channels, params, decoder, evidence, preview=None) -> dict:
    out = {"protocol": protocol, "label": label, "confidence": round(float(conf), 2),
           "channels": channels, "params": params, "decoder": decoder, "evidence": evidence}
    if preview:
        out["preview"] = preview[:60]
    return out


# ---------------------------------------------------------------------------
# Window of one channel
# ---------------------------------------------------------------------------

class _W:
    """Edges of one channel inside [start, end), at most max_edges of them."""

    def __init__(self, sig: Signal, rate: float, start: int = 0, end: int | None = None,
                 max_edges: int = MAX_EDGES):
        start = max(0, int(start))
        end = sig.n if end is None else max(start, min(int(end), sig.n))
        lo, hi = (int(x) for x in np.searchsorted(sig.e, [start, end]))
        self.truncated = hi - lo > max_edges
        if self.truncated:
            hi = lo + max_edges
            end = int(sig.e[hi])
        self.rate, self.us, self.start, self.end = float(rate), rate * 1e-6, start, end
        self.l0 = int(sig.l0 ^ (lo & 1))
        self.e = sig.e[lo:hi].astype(np.int64)
        self.n = len(self.e)
        self.lv = (self.l0 ^ ((np.arange(self.n) + 1) & 1)).astype(np.int8)  # level after each edge
        self.w = np.diff(self.e)                                              # complete pulses
        self.wl = self.lv[:-1]                                                # their levels
        self.lead = int(self.e[0] - start) if self.n else end - start
        self.tail = int(end - self.e[-1]) if self.n else 0
        self.sig = Signal(self.l0, self.e, end)

    def sub(self, k: int = SUB_EDGES) -> Signal:
        """The window cut after the first k edges (for verifying with a decoder)."""
        return self.sig if k >= self.n else Signal(self.l0, self.e[:k], int(self.e[k]))

    def level_at(self, t) -> np.ndarray:
        return (self.l0 ^ (np.searchsorted(self.e, np.asarray(t), side="right") & 1)).astype(np.int8)


def _idle(W: _W) -> int:
    """Idle level: the one that holds the long pauses (and the start / end of the window)."""
    if not len(W.w):
        return W.l0
    med = float(np.median(W.w))
    lng = W.w > 8 * med
    t = [float(W.w[lng & (W.wl == v)].sum()) for v in (0, 1)]
    t[W.l0] += W.lead
    t[int(W.lv[-1])] += W.tail
    if t[0] == t[1]:
        t = [float(W.w[W.wl == v].sum()) for v in (0, 1)]
    return int(t[1] >= t[0])


def _unit(w: np.ndarray, frac: float = 0.02) -> float:
    """Shortest pulse width that a real share of the pulses has (glitches ignored)."""
    if not len(w):
        return 0.0
    ws = np.sort(w)
    thr = max(3, int(frac * len(ws)))
    cnt = np.searchsorted(ws, ws * 1.3 + 1, side="right") - np.arange(len(ws))
    ok = np.nonzero(cnt >= thr)[0]
    if not len(ok):
        return float(np.median(ws))
    i = int(ok[0])
    return float(np.median(ws[i:i + cnt[i]]))


def _grid(w: np.ndarray, t0: float, kmax: float = 12.5) -> tuple[float, float, np.ndarray]:
    """Refine bit time t0 on pulses up to kmax bits → (T, share of pulses on the grid, k)."""
    sel = w[w < kmax * t0]
    if not len(sel) or t0 <= 0:
        return t0, 0.0, np.zeros(0, np.int64)
    k = np.maximum(1, np.round(sel / t0))
    T = float(sel.sum() / k.sum())
    k = np.maximum(1, np.round(sel / T)).astype(np.int64)
    fit = float(np.mean(np.abs(sel - k * T) <= 0.25 * T + 1))
    return T, fit, k


def _periodic(W: _W) -> dict | None:
    r = np.nonzero(W.lv == 1)[0]
    r = r[r + 1 < W.n]                         # rising edges with their falling edge
    if len(r) < 4:
        return None
    per = np.diff(W.e[r])
    med = float(np.median(per))
    frac = float(np.mean(np.abs(per - med) <= 0.05 * med + 1))
    high = (W.e[r + 1] - W.e[r]).astype(np.float64)
    return {"frac": frac, "period": med, "periods": len(per), "high": float(np.median(high)),
            "high_lo": float(np.percentile(high, 5)), "high_hi": float(np.percentile(high, 95))}


def profile(sig: Signal, rate: float, start: int = 0, end: int | None = None) -> dict:
    """Timing features of one channel in [start, end): edges, idle level, pulse widths, bit
    grid (unit_s, grid_fit), periodicity (frequency_hz, duty), bursts (groups of edges separated
    by more than 10 units). Times in seconds."""
    W = _W(sig, rate, start, end)
    out = {"edges": W.n, "truncated": W.truncated, "initial_level": W.l0,
           "idle_level": _idle(W) if W.n else W.l0}
    if W.n:
        out["first_edge_s"], out["last_edge_s"] = float(W.e[0] / rate), float(W.e[-1] / rate)
    if len(W.w) < 1:
        return out
    w = W.w
    hi, lo = w[W.wl == 1], w[W.wl == 0]
    out.update(min_pulse_s=float(w.min() / rate), max_pulse_s=float(w.max() / rate),
               median_pulse_s=float(np.median(w) / rate))
    if len(hi):
        out["median_high_s"] = float(np.median(hi) / rate)
    if len(lo):
        out["median_low_s"] = float(np.median(lo) / rate)
    t0 = _unit(w)
    T, fit, _ = _grid(w, t0)
    out.update(unit_s=T / rate, grid_fit=round(fit, 3))
    p = _periodic(W)
    out["periodic"] = bool(p and p["frac"] >= 0.9)
    if p:
        out.update(frequency_hz=rate / p["period"], duty=p["high"] / p["period"])
    gaps = np.nonzero(w > 10 * T)[0]
    out["bursts"] = int(len(gaps) + 1)
    if len(gaps):
        sizes = np.diff(np.concatenate(([-1], gaps, [len(w)]))) - 1
        out["burst_edges_median"] = int(np.median(sizes)) + 1
        out["burst_gap_min_s"] = float(w[gaps].min() / rate)
    return out


# ---------------------------------------------------------------------------
# PWM / clock
# ---------------------------------------------------------------------------

def _pwm(W: _W, ch: int) -> dict | None:
    p = _periodic(W)
    if not p or p["frac"] < 0.9:
        return None
    rate = W.rate
    f, duty = rate / p["period"], p["high"] / p["period"]
    var = (p["high_hi"] - p["high_lo"]) / p["period"]
    n = p["periods"]
    conf = 0.6 if n < 10 else 0.85 if n < 30 else 0.95
    conf = round(conf * min(1.0, p["frac"] / 0.97), 2)
    high_s = p["high"] / rate
    params = {"frequency_hz": round(f, 3), "period_s": p["period"] / rate, "duty": round(duty, 4),
              "high_s": high_s}
    if 40 <= f <= 400 and 0.4e-3 <= high_s <= 2.6e-3 and duty < 0.25:
        lo, hi = p["high_lo"] / rate * 1e3, p["high_hi"] / rate * 1e3
        proto, label = "pwm", f"Servo {f:.0f} Hz " + (f"{lo:.2f}–{hi:.2f} ms" if hi - lo > 0.05 else f"{high_s * 1e3:.2f} ms")
        params.update(servo=True, pulse_ms=round(high_s * 1e3, 3))
    elif abs(duty - 0.5) <= 0.04 and var < 0.05:
        proto, label = "clock", f"Clock {_fmt_hz(f)}"
    else:
        proto, label = "pwm", f"PWM {_fmt_hz(f)} {duty * 100:.1f} %"
    if var >= 0.05 and not params.get("servo"):
        params["duty_range"] = [round(p["high_lo"] / p["period"], 4), round(p["high_hi"] / p["period"], 4)]
        label += f" (duty {params['duty_range'][0] * 100:.0f}–{params['duty_range'][1] * 100:.0f} %)"
    dec = {"type": "sigrok", "name": "PWM", "ids": ["pwm"], "ch": {"data": ch},
           "options": {"polarity": "active-high"}}
    return _cand(proto, label, conf, {"data": ch}, params, dec,
                 f"{n} periods, {p['frac'] * 100:.0f} % within 5 % of {_fmt_s(p['period'] / rate)}")


def _burst_clock(W: _W, ch: int) -> dict | None:
    """Clock that runs in bursts (e.g. an SPI / I²C clock on its own): equal high and low
    widths inside bursts, separated by longer pauses."""
    w = W.w
    if len(w) < 16:
        return None
    t = _unit(w)
    inner = w <= 1.6 * float(np.median(w))
    if inner.mean() < 0.85 or (~inner).sum() < 1:
        return None
    hi, lo = w[inner & (W.wl == 1)], w[inner & (W.wl == 0)]
    if len(hi) < 4 or len(lo) < 4:
        return None
    mh, ml = float(np.median(hi)), float(np.median(lo))
    if np.mean(np.abs(hi - mh) <= 0.1 * mh + 1) < 0.9 or np.mean(np.abs(lo - ml) <= 0.1 * ml + 1) < 0.9:
        return None
    if t <= 0:
        return None
    nb = int((~inner).sum()) + 1
    f = W.rate / (mh + ml)
    cyc = int(round(inner.sum() / 2 / nb))
    return _cand("clock", f"Clock {_fmt_hz(f)} in bursts", 0.6, {"clk": ch},
                 {"frequency_hz": round(f, 3), "duty": round(mh / (mh + ml), 4), "bursts": nb,
                  "cycles_per_burst": cyc},
                 {"type": "sigrok", "name": "PWM", "ids": ["pwm"], "ch": {"data": ch},
                  "options": {"polarity": "active-high"}},
                 f"{nb} bursts of ≈{cyc} cycles, period {_fmt_s((mh + ml) / W.rate)}")


# ---------------------------------------------------------------------------
# UART (+ LIN, DMX512, MIDI)
# ---------------------------------------------------------------------------

# (data bits, parity) by frame length without stop bits beyond the first
_UART_VARIANTS = [(7, "none"), (7, "even"), (7, "odd"), (8, "none"), (8, "even"), (8, "odd"),
                  (9, "none"), (9, "even"), (9, "odd")]


def _uart_scan(E: list, starts: list, sidx: list, spb: float, L: int, lim: float, maxf: int) -> list:
    """Frame starts like decode_uart finds them for frames of L bits."""
    out, i, n = [], 0, len(starts)
    half, step, fl = 0.5 * spb, (L - 0.5) * spb, L * spb
    while i < n and len(out) < maxf:
        s = starts[i]
        if s + fl > lim:
            break
        j = sidx[i]
        if j + 1 < len(E) and E[j + 1] - s < half:      # start bit didn't hold: glitch
            i += 1
            continue
        out.append(s)
        i = bisect_left(starts, s + step, i + 1)
    return out


def _uart_try(W: _W, spb: float, idle: int, k: int = SUB_EDGES, maxf: int = 800) -> list[dict]:
    """All data-bit / parity variants at one bit time and polarity → frame statistics."""
    e = W.e[:k]
    lim = float(W.e[k]) if k < W.n else float(W.end)
    lv = W.lv[:len(e)]
    sidx = np.nonzero(lv != idle)[0]
    E, starts, sidx = e.tolist(), e[sidx].tolist(), sidx.tolist()
    res = []
    for L in (9, 10, 11, 12):
        fr = _uart_scan(E, starts, sidx, spb, L, lim, maxf)
        if len(fr) < 2:
            continue
        s = np.asarray(fr, np.float64)
        pts = (s[:, None] + (np.arange(L) + 0.5) * spb).astype(np.int64)
        M = (W.level_at(pts) ^ (idle ^ 1)).astype(np.int64)       # logical: 1 = mark
        brk = ~M.any(1)
        nval = int((~brk).sum())
        for d, p in _UART_VARIANTS:
            nb = d + (p != "none")
            if 1 + nb + 1 != L:
                continue
            ok = M[:, 1 + nb:].all(1)
            if p != "none":
                ones = M[:, 1:1 + nb].sum(1) & 1
                ok &= ones == (0 if p == "even" else 1)
            good = ok & ~brk
            vals = M[:, 1:1 + d] @ (1 << np.arange(d))
            res.append({"idle": idle, "d": d, "p": p, "L": L, "n": nval, "err": nval - int(good.sum()),
                        "starts": s, "vals": vals, "good": good, "brk": brk, "spb": spb})
    return res


def _uart_pick(res: list[dict], pref_idle: int = 1) -> dict | None:
    """Fewest errors (the polarity other than pref_idle must be clearly better); among (nearly)
    equal ones the shortest frame, then a parity variant if its parity never failed, then 8
    data bits."""
    res = [r for r in res if r["n"] >= 2]
    if not res:
        return None
    rate = lambda r: r["err"] / r["n"]
    best = min(res, key=lambda r: (rate(r) + (0.03 if r["idle"] != pref_idle else 0) - (0.005 if r.get("std") else 0),
                                   -r["n"]))
    br = rate(best)
    res = [r for r in res if r["idle"] == best["idle"] and r["spb"] == best["spb"]]
    ok = [r for r in res if r["err"] - r["n"] * br <= 0.02 * r["n"] + (1 if r["n"] >= 20 else 0)]
    L = min(r["L"] for r in ok)
    same = [r for r in ok if r["L"] == L]
    plain = next((r for r in same if r["p"] == "none"), None)
    for r in same:
        if r["p"] != "none" and r["n"] >= 8 and plain is not None and r["err"] == plain["err"]:
            return r
    return plain or min(same, key=lambda r: r["err"])


def _lin_check(groups: list[list[int]]) -> tuple[int, int, int]:
    """LIN frames (bytes after a break: 0x55, PID, data…, checksum) → (pid ok, classic ok,
    enhanced ok)."""
    def csum(bs):
        s = 0
        for b in bs:
            s += b
            if s > 255:
                s -= 255
        return (~s) & 0xFF
    pid_ok = cl = en = 0
    for g in groups:
        if len(g) < 2:
            continue
        pid = g[1]
        i = pid & 0x3F
        bit = lambda k: (i >> k) & 1
        p = (bit(0) ^ bit(1) ^ bit(2) ^ bit(4)) | ((1 ^ bit(1) ^ bit(3) ^ bit(4) ^ bit(5)) << 1)
        pid_ok += (pid >> 6) == p
        if len(g) >= 4:
            data, chk = g[2:-1], g[-1]
            cl += csum(data) == chk
            en += csum([pid] + data) == chk
    return pid_ok, cl, en


def _uart(W: _W, ch: int) -> list[dict]:
    rate = W.rate
    idle0 = _idle(W)
    t0 = _unit(W.w)
    if t0 < 2.5:
        return []
    tried = []
    for idle in (idle0, 1 - idle0):
        act = W.w[W.wl != idle]
        if len(act) < 2:
            continue
        T, fit, k = _grid(act, t0, 10.5)
        if fit < 0.7 or T < 2.5 or not (k >= 2).any():
            continue
        baud_m = rate / T
        baud = _snap(baud_m, STD_BAUDS, 0.025)
        if baud:
            tried += _uart_try(W, rate / baud, idle)
            continue
        # not a standard rate; with few samples per bit the measurement is coarse: then also try
        # the nearest standard rate, which wins if it decodes as well
        tried += _uart_try(W, rate / _sig(baud_m), idle)
        near = _snap(baud_m, STD_BAUDS, min(0.08, 0.5 / T)) if T < 12 else None
        if near:
            for r in _uart_try(W, rate / near, idle):
                r["std"] = True
                tried.append(r)
    # idle high unless the line rests low at both ends of the window (inverted UART is rare;
    # DMX / LIN breaks make the low level look like the idle one)
    r = _uart_pick(tried, 0 if W.l0 == 0 and W.lv[-1] == 0 else 1)
    if r is None:
        return []
    n, err, spb = r["n"], r["err"], r["spb"]
    good_frames = n - err
    if good_frames < 2:
        return []
    baud = int(round(rate / spb))
    d, p, idle = r["d"], r["p"], r["idle"]
    starts, vals, good, brk = r["starts"], r["vals"], r["good"], r["brk"]
    # two stop bits: back-to-back frames never start earlier than one extra bit after the stop bit
    gap = np.diff(starts) / spb - r["L"]
    tight = gap[gap < 2.5]
    stop = 2 if len(tight) >= 5 and tight.min() >= 0.75 else 1
    nvals = vals[good].tolist()
    nb = int(brk.sum())
    # breaks are normal before a LIN sync byte (0x55) and in DMX512, otherwise they count as errors
    nxt = np.concatenate((vals[1:], [-1]))
    lin_brk = int((brk & (nxt == 0x55) & np.concatenate((good[1:], [False]))).sum())
    dmx = abs(baud - 250000) <= 2500
    conf = _conf(good_frames, err + (0 if dmx else nb - lin_brk))
    top = max(np.bincount(np.asarray(nvals, np.int64)).max() / len(nvals), 0) if nvals else 1
    if (good_frames >= 4 and top > 0.8) or (good_frames >= 10 and len(set(nvals)) <= 2):
        conf = min(conf, 0.6)                           # (almost) one value only: not much data
    pv, fmt = _preview(nvals)
    pch = {"none": "N", "even": "E", "odd": "O"}[p]
    setting = f"{d}{pch}{stop}"
    inv = idle == 0
    params = {"baud": baud, "data_bits": d, "parity": p, "stop_bits": stop, "invert": inv}
    label = f"UART {baud} {setting}" + (" inverted" if inv else "")
    dec = {"type": "uart", "name": "UART", "ch": {"rx": ch}, "baud": baud, "data_bits": d,
           "parity": p, "stop_bits": stop, "invert": inv, "fmt": fmt}
    ev = (f"{good_frames} frames, {err} framing/parity errors" + (f", {nb} breaks" if nb else "")
          + f"; bit {_fmt_s(spb / rate)} (measured {rate / spb:.0f} baud)")
    out = [_cand("uart", label, conf, {"rx": ch}, params, dec, ev, pv)]
    sopt = {"baudrate": baud, "data_bits": d, "parity": p, "stop_bits": 1.0,
            "invert_rx": "yes" if inv else "no", "format": "hex"}

    # LIN: breaks (≥ 13 bits dominant) each followed by the sync byte 0x55
    if not inv and 1000 <= baud <= 20000 and d == 8 and p == "none" and nb:
        groups, cur = [], None
        for v, g, b in zip(vals.tolist(), good.tolist(), brk.tolist()):
            if b:
                cur = []
                groups.append(cur)
            elif cur is not None and g:
                cur.append(v)
        groups = [g for g in groups if g and g[0] == 0x55]
        if groups:
            pid_ok, cl, en = _lin_check(groups)
            ver = 1 if cl > en else 2
            ck = max(cl, en)
            nfull = sum(len(g) >= 4 for g in groups)
            c = _conf(len(groups), nb - len(groups))
            if ck >= max(1, nfull // 2) and pid_ok >= len(groups) // 2:
                c = min(0.99, c + 0.04)
            elif pid_ok < len(groups) // 2:
                c -= 0.15
            pids = " ".join(f"{g[1] & 0x3F:02X}" for g in groups if len(g) > 1)
            out.append(_cand("lin", f"LIN {baud} baud (v{ver})", max(c, conf + 0.01), {"rx": ch},
                             {"baud": baud, "version": ver, "frames": len(groups)},
                             {"type": "sigrok", "name": "LIN", "ids": ["uart", "lin"], "ch": {"rx": ch},
                              "options": {**sopt, "version": ver}},
                             f"{len(groups)} breaks + sync 0x55, {pid_ok} PID parity ok, "
                             f"checksum ok: classic {cl} / enhanced {en} of {nfull}",
                             f"IDs {pids}" if pids else None))

    # DMX512: 250 kbaud, breaks ≥ 88 µs, start code + slots
    if not inv and abs(baud - 250000) <= 2500 and d == 8 and p == "none" and nb:
        lows = W.w[W.wl == 0]
        nbrk = int(((lows >= 88 * W.us) & (lows < 1e6 * W.us)).sum())
        if nbrk:
            first = []
            for v, g, b in zip(vals.tolist(), good.tolist(), brk.tolist()):
                if b and first and len(first[-1]) == 0:
                    continue
                if b:
                    first.append([])
                elif first and g and len(first[-1]) < 12:
                    first[-1].append(v)
            pkts = [f for f in first if f]
            c = max(_conf(nbrk, 0, 10), conf) + 0.02
            pv = ("start " + f"{pkts[0][0]:02X} slots " + " ".join(f"{x:02X}" for x in pkts[0][1:])) if pkts else None
            out.append(_cand("dmx512", "DMX512", min(0.99, c), {"dmx": ch},
                             {"baud": 250000, "stop_bits": 2, "packets": nbrk},
                             {"type": "sigrok", "name": "DMX512", "ids": ["dmx512"], "ch": {"dmx": ch},
                              "options": {}},
                             f"{nbrk} breaks ≥ 88 µs, {good_frames} slots, {err} errors", pv))

    # MIDI: 31 250 baud 8N1 with status bytes
    if not inv and baud == 31250 and d == 8 and p == "none" and any(v >= 0x80 for v in nvals):
        pvm = " ".join(f"{v:02X}" for v in nvals[:20])
        out.append(_cand("midi", "MIDI", min(0.99, conf + 0.02), {"rx": ch}, {"baud": 31250},
                         {"type": "sigrok", "name": "MIDI", "ids": ["uart", "midi"], "ch": {"rx": ch},
                          "options": sopt},
                         ev + f"; {sum(v >= 0x80 for v in nvals)} status bytes", pvm))
    return out


# ---------------------------------------------------------------------------
# CAN
# ---------------------------------------------------------------------------

def _can(W: _W, ch: int) -> dict | None:
    if _idle(W) != 1 or W.n < 20:
        return None
    t0 = _unit(W.w)
    if t0 < 3:
        return None
    T, fit, k = _grid(W.w, t0, 10.5)
    if fit < 0.8 or not len(k):
        return None
    dom = W.w[W.wl == 0]
    if np.mean(dom <= 6.5 * T) < 0.95:              # stuffing: ≤ 5 equal bits (6 = error flag)
        return None
    br_m = W.rate / T
    if not 5_000 <= br_m <= 1_100_000:
        return None
    br = _snap(br_m, CAN_RATES, 0.04) or _sig(br_m, 3)
    sub = W.sub()
    best = None
    for sp in (0.75, 0.6, 0.875):
        ann = decode_can(sub, W.rate, br, sp)
        ok = [a for a in ann if a["text"].startswith("CRC") and a["kind"] != "err"]
        bad = [a for a in ann if a["kind"] == "err" and a.get("err") in ("crc", "stuff", "form")]
        if best is None or len(ok) - len(bad) > best[0]:
            best = (len(ok) - len(bad), sp, ann, len(ok), len(bad))
        if ok and not bad:
            break
    _, sp, ann, nok, nbad = best
    if nok < 1:
        return None
    ids = [a for a in ann if a["text"].startswith("ID ") and a["kind"] == "data"]
    ext = any("ext" in a["text"] for a in ids)
    pv, frame = [], None
    for a in ann:
        if a["text"].startswith("ID "):
            frame = [a["text"][3:]]
            pv.append(frame)
        elif frame is not None and a["kind"] == "data":
            frame.append(a["text"])
    pvs = "; ".join(f[0] + (": " + " ".join(f[1:]) if len(f) > 1 else "") for f in pv[:4])
    label = f"CAN {br // 1000 if br % 1000 == 0 else br / 1000:g} kbit/s" + (" (extended IDs)" if ext else "")
    return _cand("can", label, _conf(nok, nbad, 8), {"rx": ch},
                 {"bitrate": int(br), "sample_point": sp, "extended": ext},
                 {"type": "can", "name": "CAN", "ch": {"rx": ch}, "bitrate": int(br), "sample_point": sp,
                  "fmt": "hex"},
                 f"{nok} frames with CRC ok, {nbad} errors; bit {_fmt_s(T / W.rate)} "
                 f"(measured {br_m / 1000:.1f} kbit/s)", pvs)


# ---------------------------------------------------------------------------
# 1-Wire, WS2812
# ---------------------------------------------------------------------------

def _onewire(W: _W, ch: int) -> dict | None:
    if _idle(W) != 1:
        return None
    lows = W.w[W.wl == 0] / W.us
    if len(lows) < 10:
        return None
    res = []
    # (reset min, max, write-1 low max, write-0 low min, max) in µs
    for od, (r0, r1, s1, s0a, s0b) in ((False, (400, 1200, 16, 45, 125)), (True, (45, 100, 2.5, 5.5, 16))):
        nres = int(((lows >= r0) & (lows <= r1)).sum())
        slots = lows[lows < r0]
        if not nres or not len(slots) or np.mean((slots <= s1) | ((slots >= s0a) & (slots <= s0b))) < 0.9:
            continue
        ann = decode_onewire(W.sub(), W.rate, od)
        resets = sum(a["text"] == "RESET" for a in ann)
        pres = sum(a["text"] == "PRESENCE" for a in ann)
        byt = [a for a in ann if "val" in a and a["kind"] != "err"]
        err = sum(a["kind"] == "err" for a in ann)
        if pres < 1 or len(byt) < 2:
            continue
        c = _conf(len(byt), err)
        if pres < 2:
            c = min(c, 0.75)
        res.append((c, od, resets, pres, byt, err))
    if not res:
        return None
    c, od, resets, pres, byt, err = max(res, key=lambda x: x[0])
    pv = " ".join(a["text"].split(" (")[0] if a["kind"] == "ctrl" else a["text"] for a in byt[:12])
    return _cand("onewire", "1-Wire" + (" overdrive" if od else ""), c, {"data": ch},
                 {"overdrive": od},
                 {"type": "onewire", "name": "1-Wire", "ch": {"data": ch}, "overdrive": od, "fmt": "hex"},
                 f"{resets} resets, {pres} presence pulses, {len(byt)} bytes, {err} errors", pv)


def _ws2812(W: _W, ch: int) -> dict | None:
    us = W.us
    if us < 4 or _idle(W) != 0 or W.n < 48:
        return None
    hw = W.w[W.wl == 1] / us
    lw = W.w[W.wl == 0] / us
    if not len(hw) or np.mean((hw >= 0.12) & (hw <= 1.5)) < 0.95:
        return None
    inner = lw[lw < 20]
    if not len(inner):
        return None
    per = float(np.median(hw)) + float(np.median(inner))
    if not 0.8 <= per <= 2.8:                          # bit period (WS2811 slow mode: 2.5 µs)
        return None
    resets = int((lw >= 20).sum())
    if not resets:                                     # a plain PWM, not LED frames
        return None
    # two high-width clusters → threshold between them
    hs = np.sort(hw)
    gaps = np.diff(hs)
    j = int(np.argmax(gaps)) if len(gaps) else 0
    two = bool(len(gaps)) and gaps[j] > 0.15 and 0.005 < (j + 1) / len(hs) < 0.995
    thr = float((hs[j] + hs[j + 1]) / 2) if two else 0.6
    # bits per frame
    ri = np.nonzero(W.lv == 1)[0]
    rise = W.e[ri]
    brk = np.nonzero(np.diff(rise) > 20 * us)[0]
    sizes = np.diff(np.concatenate(([-1], brk, [len(rise) - 1])))
    full = sizes[:-1] if W.lv[-1] == 1 or len(sizes) > 1 else sizes
    order = "GRB"
    if len(full) and np.mean(full % 24 == 0) < 0.5 and np.mean(full % 32 == 0) >= 0.5:
        order = "GRBW"
    ann = decode_ws2812(W.sub(), W.rate, order, thr, thr)
    leds = [a for a in ann if a["kind"] == "data"]
    err = sum(a["kind"] == "err" for a in ann)
    if len(leds) < 2:
        return None
    c = _conf(len(leds), err)
    if not two:
        c = min(c, 0.75)
    nb = 8 * len(order)
    if len(full) and np.mean(full % nb == 0) < 0.5:
        c -= 0.2
    pv = " ".join(a["text"] for a in leds[:7])
    return _cand("ws2812", f"WS2812 {order}", c, {"data": ch},
                 {"order": order, "t0h_max_us": round(thr, 3), "t1h_min_us": round(thr, 3),
                  "period_us": round(per, 3), "leds": int(np.median(full) // nb) if len(full) else len(leds)},
                 {"type": "ws2812", "name": "WS2812", "ch": {"data": ch}, "order": order,
                  "t0h_max_us": round(thr, 3), "t1h_min_us": round(thr, 3), "reset_us": 20},
                 f"{len(leds)} LEDs, {err} errors, {resets} resets; bit {per:.2f} µs, "
                 f"high {hs[0]:.2f}–{hs[-1]:.2f} µs", pv)


# ---------------------------------------------------------------------------
# Infrared: NEC, RC5, SIRC (demodulated receiver output, either polarity)
# ---------------------------------------------------------------------------

def _ir_polarity(W: _W) -> tuple[int, int]:
    """(idle level, active level) of an IR receiver line."""
    idle = _idle(W)
    return idle, 1 - idle


def _nec(W: _W, ch: int) -> dict | None:
    idle, act = _ir_polarity(W)
    w, wl = W.w / (W.us * 1e3), W.wl                 # ms
    hdr = np.nonzero((wl == act) & (w >= 7.5) & (w <= 10.5))[0]
    hdr = hdr[hdr + 1 < len(w)]
    if not len(hdr):
        return None
    frames, reps, bad, pv = 0, 0, 0, []
    for k in hdr[:200].tolist():
        sp = w[k + 1]
        if 1.8 <= sp <= 2.8:
            reps += 1
            continue
        if not 3.6 <= sp <= 5.4:
            bad += 1
            continue
        if k + 66 > len(w):                           # cut off by the end of the window
            continue
        mk, sc = w[k + 2:k + 66:2], w[k + 3:k + 67:2]
        if len(sc) < 32 or not ((mk >= 0.35) & (mk <= 0.85)).all() or not ((sc >= 0.35) & (sc <= 1.95)).all():
            bad += 1
            continue
        bits = (sc > 1.1).astype(np.int64)
        v = [int(bits[8 * i:8 * i + 8] @ (1 << np.arange(8))) for i in range(4)]
        if v[2] ^ v[3] != 0xFF:
            bad += 1
            continue
        frames += 1
        a = f"{v[0]:02X}" if v[0] ^ v[1] == 0xFF else f"{v[1] << 8 | v[0]:04X}"
        pv.append(f"addr {a} cmd {v[2]:02X}")
    if frames < 1:
        return None
    c = _conf(frames + reps, bad, 6)
    if frames + reps < 2:
        c = min(c, 0.65)
    pol = "active-low" if act == 0 else "active-high"
    return _cand("ir_nec", "IR NEC" + (" (active-high)" if act else ""), c, {"ir": ch},
                 {"polarity": pol, "frames": frames, "repeats": reps},
                 {"type": "sigrok", "name": "IR NEC", "ids": ["ir_nec"], "ch": {"ir": ch},
                  "options": {"polarity": pol}},
                 f"{frames} frames (command checks ok), {reps} repeat codes, {bad} bad", "; ".join(pv[:4]))


def _sirc(W: _W, ch: int) -> dict | None:
    idle, act = _ir_polarity(W)
    w, wl = W.w / (W.us * 1e3), W.wl
    hdr = np.nonzero((wl == act) & (w >= 1.9) & (w <= 2.9))[0]
    if not len(hdr):
        return None
    frames, bad, pv = 0, 0, []
    for k in hdr[:200].tolist():
        bits, j = [], k + 1
        while j + 1 < len(w) and 0.35 <= w[j] <= 0.9 and len(bits) < 21:
            m = w[j + 1]
            if 0.35 <= m <= 0.85:
                bits.append(0)
            elif 0.95 <= m <= 1.5:
                bits.append(1)
            else:
                break
            j += 2
        if len(bits) in (12, 15, 20):
            frames += 1
            cmd = sum(b << i for i, b in enumerate(bits[:7]))
            adr = sum(b << i for i, b in enumerate(bits[7:]))
            pv.append(f"cmd {cmd} addr {adr}")
        else:
            bad += 1
    if frames < 1:
        return None
    c = _conf(frames, bad, 6)
    if frames < 2:
        c = min(c, 0.65)
    pol = "active-low" if act == 0 else "active-high"
    return _cand("ir_sirc", "IR Sony SIRC" + (" (active-high)" if act else ""), c, {"ir": ch},
                 {"polarity": pol, "frames": frames},
                 {"type": "sigrok", "name": "IR SIRC", "ids": ["ir_sirc"], "ch": {"ir": ch},
                  "options": {"polarity": pol}},
                 f"{frames} frames (2.4 ms header, 0.6/1.2 ms bits), {bad} bad", "; ".join(pv[:4]))


def _rc5(W: _W, ch: int) -> dict | None:
    idle, act = _ir_polarity(W)
    us = W.us
    w = W.w / us
    gap = w > 2600
    inner = w[~gap]
    if len(inner) < 10:
        return None
    k = np.round(inner / 889.0)
    if np.mean((k >= 1) & (k <= 2) & (np.abs(inner - k * 889) <= 0.25 * 889)) < 0.9:
        return None
    h = float(inner.sum() / np.maximum(1, k).sum()) * us     # half bit in samples
    # frames: first edge after an idle gap (or the window start) is the middle of start bit S1
    starts = [0] + (np.nonzero(gap)[0] + 1).tolist()
    frames, bad, ext, pv = 0, 0, False, []
    for i in starts[:100]:
        if i >= W.n or W.lv[i] != act:
            continue
        t0 = float(W.e[i])
        stop = i
        while stop + 1 < W.n and W.e[stop + 1] - W.e[stop] <= 2600 * us:
            stop += 1
        last = float(W.e[stop])
        if not 25.5 * h <= last - t0 <= 27.5 * h:
            bad += 1
            continue
        mids = t0 + 2 * h * np.arange(14)
        a = W.level_at((mids + 0.5 * h).astype(np.int64))
        b = W.level_at((mids - 0.5 * h).astype(np.int64))
        if (a == b).any():
            bad += 1
            continue
        bits = (a == act).astype(np.int64).tolist()
        frames += 1
        ext |= bits[1] == 0
        adr = int("".join(map(str, bits[3:8])), 2)
        cmd = int("".join(map(str, bits[8:14])), 2) | (0 if bits[1] else 64)
        pv.append(f"addr {adr} cmd {cmd}")
    if frames < 1:
        return None
    c = _conf(frames, bad, 6)
    if frames < 2:
        c = min(c, 0.65)
    pol = "active-low" if act == 0 else "active-high"
    return _cand("ir_rc5", "IR RC5" + (" extended" if ext else "") + (" (active-high)" if act else ""), c,
                 {"ir": ch}, {"polarity": pol, "half_bit_us": round(h / us, 1), "extended": ext, "frames": frames},
                 {"type": "sigrok", "name": "IR RC5", "ids": ["ir_rc5"], "ch": {"ir": ch},
                  "options": {"polarity": pol, "protocol": "extended" if ext else "standard"}},
                 f"{frames} Manchester frames of 14 bits, half bit {h / us:.0f} µs, {bad} bad",
                 "; ".join(pv[:4]))


# ---------------------------------------------------------------------------
# AM230x / DHT11
# ---------------------------------------------------------------------------

def _am230x(W: _W, ch: int) -> dict | None:
    if _idle(W) != 1:
        return None
    w, wl = W.w / W.us, W.wl                           # µs
    st = np.nonzero((wl == 0) & (w >= 500) & (w <= 30000))[0]
    if not len(st):
        return None
    ok, bad, dht11, pv, start_ms = 0, 0, 0, [], []
    for k in st[:100].tolist():
        # host start low, release (high), sensor 80 µs low + 80 µs high, 40 × (50 µs low, 26/70 µs high)
        j = k + 1
        if j + 3 + 80 > len(w) + 1 or not (5 <= w[j] <= 250 and 50 <= w[j + 1] <= 120 and 50 <= w[j + 2] <= 120):
            bad += 1
            continue
        lows, highs = w[j + 3:j + 83:2], w[j + 4:j + 84:2]
        if len(highs) < 39 or len(lows) < 40:
            bad += 1
            continue
        highs = np.concatenate((highs, [100.0]))[:40] if len(highs) == 39 else highs
        if not ((lows >= 30) & (lows <= 90)).all() or not ((highs >= 10) & (highs <= 100)).all():
            bad += 1
            continue
        bits = (highs > 48).astype(np.int64)
        b = [int(bits[8 * i:8 * i + 8] @ (1 << np.arange(8)[::-1])) for i in range(5)]
        if sum(b[:4]) & 0xFF != b[4]:
            bad += 1
            continue
        ok += 1
        start_ms.append(w[k] / 1e3)
        if b[0] > 3:
            dht11 += 1
            pv.append(f"{b[0] + b[1] / 10:.1f} %RH {b[2] + (b[3] & 0x7F) / 10:.1f} °C")
        else:
            t = ((b[2] & 0x7F) << 8 | b[3]) / 10 * (-1 if b[2] & 0x80 else 1)
            pv.append(f"{(b[0] << 8 | b[1]) / 10:.1f} %RH {t:.1f} °C")
    if ok < 1:
        return None
    dev = "dht11" if dht11 > ok / 2 or (dht11 == ok / 2 and np.median(start_ms) >= 10) else "am230x/rht"
    c = _conf(ok, bad, 6)
    if ok < 2:
        c = min(c, 0.65)
    return _cand("am230x", "DHT11" if dev == "dht11" else "AM230x / DHT22", c, {"sda": ch},
                 {"device": dev, "readings": ok},
                 {"type": "sigrok", "name": "AM230x", "ids": ["am230x"], "ch": {"sda": ch},
                  "options": {"device": dev}},
                 f"{ok} readings with checksum ok, {bad} bad; start pulse {np.median(start_ms):.1f} ms",
                 "; ".join(pv[:3]))


# ---------------------------------------------------------------------------
# USB PD (BMC), generic Manchester / biphase
# ---------------------------------------------------------------------------

_S1, _S2, _S3, _R1, _R2 = 0b11000, 0b10001, 0b00110, 0b00111, 0b11001
_PD_SOP = {(_S1, _S1, _S1, _S2): "SOP", (_S1, _S1, _S3, _S3): "SOP'", (_S1, _S3, _S1, _S3): "SOP''",
           (_S1, _R2, _R2, _S3): "SOP'_Debug", (_S1, _R2, _S3, _S2): "SOP''_Debug",
           (_R1, _S1, _R1, _S3): "Cable Reset", (_R1, _R1, _R1, _R2): "Hard Reset"}


def _bmc_bits(pulses: list, thr: float) -> list[int]:
    bits, half = [], False
    for p in pulses:
        if p > thr:
            bits.append(0)
            half = False
        elif half:
            bits.append(1)
            half = False
        else:
            half = True
    return bits


def _usb_pd(W: _W, ch: int) -> dict | None:
    w = W.w / W.us
    inner = w < 5.0                                     # sigrok's packet end: 3 × 1.67 µs
    if inner.sum() < 50:
        return None
    wi = w[inner]
    if np.mean((wi >= 1.1) & (wi <= 4.3)) < 0.9:
        return None
    lng = wi[wi > 2.5]
    if not len(lng):
        return None
    br = 1e6 / float(np.median(lng))
    if not 240e3 <= br <= 360e3:
        return None
    cuts = np.nonzero(~inner)[0]
    bounds = np.concatenate(([-1], cuts, [len(w)]))
    pkts, junk, kinds = 0, 0, {}
    for a, b in zip(bounds[:-1].tolist(), bounds[1:].tolist()):
        if b - a - 1 < 50:
            continue
        if pkts + junk >= 200:
            break
        bits = _bmc_bits(w[a + 1:b].tolist(), 2.5)
        sym = lambda i: bits[i] | bits[i + 1] << 1 | bits[i + 2] << 2 | bits[i + 3] << 3 | bits[i + 4] << 4
        hit = None
        for i in range(min(len(bits) - 19, 120)):
            hit = _PD_SOP.get((sym(i), sym(i + 5), sym(i + 10), sym(i + 15)))
            if hit:
                break
        if hit:
            pkts += 1
            kinds[hit] = kinds.get(hit, 0) + 1
        else:
            junk += 1
    if pkts < 1:
        return None
    c = _conf(pkts, junk, 8)
    if pkts < 2:
        c = min(c, 0.65)
    return _cand("usb_pd", "USB PD (BMC)", c, {"cc1": ch}, {"bitrate": round(br)},
                 {"type": "sigrok", "name": "USB PD", "ids": ["usb_power_delivery"], "ch": {"cc1": ch},
                  "options": {"fulltext": "no"}},
                 f"{pkts} packets with preamble + start of packet, {junk} without; {br / 1e3:.0f} kbit/s",
                 ", ".join(f"{v}× {k}" for k, v in kinds.items()))


def _manchester(W: _W, ch: int) -> dict | None:
    """Two pulse widths in a 1:2 ratio inside bursts → Manchester / biphase, label only."""
    t0 = _unit(W.w)
    if t0 < 2:
        return None
    inner = W.w[W.w <= 3.5 * t0]
    if len(inner) < 32 or len(inner) < 0.8 * len(W.w):
        return None
    T, fit, k = _grid(inner, t0, 3.5)
    if fit < 0.95 or not len(k):
        return None
    one, two = np.mean(k == 1), np.mean(k == 2)
    if one + two < 0.97 or min(one, two) < 0.08:
        return None
    br = W.rate / (2 * T)
    return _cand("manchester", f"Manchester / biphase ≈{_fmt_hz(br)[:-2]}bit/s", 0.55, {"data": ch},
                 {"bitrate": round(br), "half_bit_s": T / W.rate}, None,
                 f"pulses of 1 and 2 half bits ({_fmt_s(T / W.rate)}): {one * 100:.0f} % / {two * 100:.0f} %")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def detect_channel(sig: Signal, rate: float, ch: int, start: int = 0, end: int | None = None) -> list[dict]:
    """Ranked single-pin candidates for channel `ch` (0-based) in [start, end)."""
    W = _W(sig, rate, start, end)
    if W.n < 4:
        return []
    out = []
    ws = _ws2812(W, ch)
    if ws:
        out.append(ws)
    pw = _pwm(W, ch)
    if pw:
        out.append(pw)
    if not (pw and pw["confidence"] >= 0.85):
        for f in (_uart, _can, _onewire, _nec, _rc5, _sirc, _am230x, _usb_pd):
            r = f(W, ch)
            if isinstance(r, list):
                out += r
            elif r:
                out.append(r)
        if not any(c["confidence"] >= 0.7 for c in out):
            for f in (_manchester, _burst_clock):
                r = f(W, ch)
                if r:
                    out.append(r)
    # a protocol whose framing verified (reset/presence, header, CRC, checksum, SOP) beats a
    # generic fit (UART stop bits, PWM periods) of the same edges
    spec = max((c["confidence"] for c in out if c["protocol"] in _SPECIFIC), default=0)
    if spec >= 0.7:
        for c in out:
            if c["protocol"] in _GENERIC:
                c["confidence"] = round(min(c["confidence"], spec - 0.05), 2)
    out.sort(key=lambda c: -c["confidence"])
    return out


_SPECIFIC = {"can", "onewire", "ws2812", "ir_nec", "ir_rc5", "ir_sirc", "am230x", "usb_pd"}
_GENERIC = {"uart", "pwm", "clock", "manchester"}


def _merge_uarts(best: list[dict]) -> list[dict]:
    """Two single UART channels with the same settings → one decoder with rx + tx."""
    out, used = [], set()
    for i, a in enumerate(best):
        if i in used:
            continue
        if a["protocol"] == "uart":
            j = next((j for j in range(i + 1, len(best)) if j not in used and best[j]["protocol"] == "uart"
                      and best[j]["params"] == a["params"]), None)
            if j is not None:
                b = best[j]
                used.add(j)
                rx, tx = a["channels"]["rx"], b["channels"]["rx"]
                dec = dict(a["decoder"], ch={"rx": rx, "tx": tx})
                if b["decoder"].get("fmt") == "hex":
                    dec["fmt"] = "hex"
                out.append(_cand("uart", a["label"], min(a["confidence"], b["confidence"]),
                                 {"rx": rx, "tx": tx}, a["params"], dec,
                                 f"{_chn(rx)}: {a['evidence']} | {_chn(tx)}: {b['evidence']}",
                                 a.get("preview")))
                continue
        out.append(a)
    return out


def detect(signals: list[Signal], rate: float, channels: list[int] | None = None,
           start: int = 0, end: int | None = None, buses: bool = True,
           min_confidence: float = 0.5) -> dict:
    """Detect protocols on `channels` (0-based, default all) in [start, end). Returns
    {"channels": {ch: [cand…]}, "buses": [cand…], "best": [cand…], "idle": [ch…], "ms": float};
    "best" is a non-overlapping selection: buses with confidence ≥ 0.7 claim their channels
    first, then the best single-pin result per remaining channel."""
    t0 = time.perf_counter()
    channels = list(range(len(signals))) if channels is None else [int(c) for c in channels]
    res, idle = {}, []
    for c in channels:
        s = signals[c]
        lo, hi = np.searchsorted(s.e, [max(0, int(start)), s.n if end is None else int(end)])
        if hi - lo < 4:
            idle.append(c)
            res[c] = []
            continue
        res[c] = [x for x in detect_channel(s, rate, c, start, end) if x["confidence"] >= min_confidence]
    bus = []
    if buses and len(channels) > 1:
        try:
            from atk.autodetect_bus import detect_buses
            bus = [b for b in detect_buses(signals, rate, channels, start, end)
                   if b["confidence"] >= min_confidence]
        except (ImportError, NotImplementedError):
            bus = []
    bus.sort(key=lambda b: -b["confidence"])
    best, claimed = [], set()
    for b in bus:
        chs = set(int(v) for v in b["channels"].values() if v is not None)
        if b["confidence"] >= 0.7 and not chs & claimed:
            best.append(b)
            claimed |= chs
    single = [res[c][0] for c in channels if c not in claimed and res[c]]
    if not any(b["protocol"] == "uart" for b in bus):
        single = _merge_uarts(single)
    best += single
    first = lambda c: min(int(v) for v in c["channels"].values() if v is not None)
    best.sort(key=first)
    return {"channels": res, "buses": bus, "best": best, "idle": idle,
            "ms": round((time.perf_counter() - t0) * 1e3, 1)}
