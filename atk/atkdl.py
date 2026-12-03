"""
atk.atkdl — read and write ATK-Logic session files (.atkdl).

An .atkdl file is a zip archive:

    <ch>/0-<k>.bin      block k of channel ch: 1 MiB of packed samples (LSB = earliest),
                        i.e. samples k·8 Mi … (k+1)·8 Mi − 1. Blocks without an edge may be
                        left out; they continue the level around them.
    <ch>/channel.ini    "Channel <ch>", a number, the sample count, then 320 lines "0,0"
    channel.ini         session (root): SessionName, SamplingFrequency (kHz), SamplingDepth
                        (planned), TriggerSamplingDepth (pre-trigger samples), Decodes (ids of the
                        decoder files, ";"-separated), optional CollectDate / TriggerDate
                        ("yyyy-MM-dd hh:mm:ss.zzz"), GlitchRemoval, MaxUnitRecord
    set.ini             [DL16 Plus] section: channelsSet (enable, trigger) and settingData
                        (setHz = sample rate, setTime = ms, thresholdLevel, triggerPosition, …)
    vernier.ini         markers: "Trigger,<colour>,<position in ns>,"
    <number>            one file per protocol decoder, sigrok decoder settings as JSON

Format worked out from the vendor's sample files (/opt/apps/atk-logic/test).
"""
from __future__ import annotations

import io, json, re, time, zipfile
from datetime import datetime

import numpy as np

from atk import analysis as A

NCH = 16
BLOCK = 1 << 20                 # bytes per block file
BLOCK_SAMPLES = BLOCK * 8


class AtkdlFile:
    """Contents of one session: 16 Signals plus the settings that matter here."""

    def __init__(self, rate: int, signals: list, enabled: list[int], names: list[str],
                 threshold_v: float | None = None, trigger_ns: int | None = None,
                 decoders: list[dict] | None = None, settings: dict | None = None,
                 session: dict | None = None, t: float | None = None):
        self.rate, self.signals, self.enabled, self.names = rate, signals, enabled, names
        self.session = session or {}            # root channel.ini (key=value)
        self.t = t                              # capture time (CollectDate), Unix seconds
        self.threshold_v, self.trigger_ns = threshold_v, trigger_ns
        self.decoders = decoders or []          # sigrok decoder settings as stored by ATK-Logic
        self.settings = settings or {}          # settingData from set.ini

    @property
    def trigger_sample(self) -> int | None:
        return None if self.trigger_ns is None else int(round(self.trigger_ns * self.rate / 1e9))

    def our_decoders(self, sigrok: bool = True) -> list[dict]:
        """The file's decoders as run_decoders() configs: our own decoder where there is one,
        otherwise (and for stacks such as I²C → 24xx EEPROM) the sigrok decoders, if installed."""
        out = []
        for x in self.decoders:
            ours = to_our_decoder(x)
            stack = to_sigrok_decoder(x) if sigrok else None
            if ours and not (stack and len(stack["ids"]) > 1):
                out.append(ours)
            elif stack:
                from atk import sigrok as G
                if G.available() and all(any(d["id"] == i for d in G.list_decoders()) for i in stack["ids"]):
                    out.append(stack)
                elif ours:
                    out.append(ours)
        return out


def _ini_value(text: str, key: str) -> str | None:
    m = re.search(rf"^{key}=(.*)$", text, re.M)
    return m.group(1).strip() if m else None


def _channel_signal(z: zipfile.ZipFile, ch: int, names: list[str]) -> A.Signal | None:
    """Signal of one channel; missing blocks repeat the surrounding level."""
    blocks = {}
    for name in names:
        m = re.fullmatch(rf"{ch}/\d+-(\d+)\.bin", name)
        if m:
            blocks[int(m.group(1))] = name
    try:
        n = int(z.read(f"{ch}/channel.ini").decode("utf-8", "replace").splitlines()[2])
    except (KeyError, IndexError, ValueError):
        n = 0
    if not blocks or n <= 0:
        return None
    parts, level, first = [], None, None
    for k in range(-(-n // BLOCK_SAMPLES)):
        if k in blocks:
            p = np.frombuffer(z.read(blocks[k]), np.uint8)
            if len(p) < BLOCK:
                p = np.concatenate([p, np.full(BLOCK - len(p), 0xFF if p[-1] >> 7 else 0, np.uint8)])
            l0, e = A.packed_edges(p)
            if level is None:
                first = l0
            elif l0 != level:
                e = np.concatenate([[0], e])
            parts.append(e.astype(np.int64) + k * BLOCK_SAMPLES)
            level = int(p[-1] >> 7)
        elif level is None:                      # leading gap: level of the first present block
            nxt = min(b for b in blocks if b > k)
            level = first = int(np.frombuffer(z.read(blocks[nxt]), np.uint8)[0] & 1)
    e = np.concatenate(parts) if parts else np.zeros(0, np.int64)
    return A.Signal(first or 0, e[e < n].astype(np.int32), n)


def read_atkdl(src) -> AtkdlFile:
    """src: path, bytes or a file object."""
    z = zipfile.ZipFile(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src)
    names = z.namelist()
    st = z.read("set.ini").decode("utf-8", "replace") if "set.ini" in names else ""
    sd = json.loads(_ini_value(st, "settingData") or "{}")
    session = {}
    if "channel.ini" in names:                      # root channel.ini: key=value lines
        for line in z.read("channel.ini").decode("utf-8", "replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                session[k.strip()] = v.strip()
    rate = int(sd.get("setHz") or 0) or int(float(session.get("SamplingFrequency") or 0) * 1000)
    if rate <= 0:
        raise ValueError("no sample rate (set.ini settingData.setHz / channel.ini SamplingFrequency)")
    when = None
    for key in ("CollectDate", "TriggerDate"):
        try:
            when = datetime.strptime(session[key], "%Y-%m-%d %H:%M:%S.%f").timestamp()
            break
        except (KeyError, ValueError):
            pass
    chset = json.loads(_ini_value(st, "channelsSet") or "[]")
    sigs, ch_names = [], []
    for ch in range(NCH):
        s = _channel_signal(z, ch, names)
        sigs.append(s)
        try:
            label = z.read(f"{ch}/channel.ini").decode("utf-8", "replace").splitlines()[0].strip()
        except (KeyError, IndexError):
            label = ""
        ch_names.append(f"CH{ch + 1:02d}" if not label or label.lower() == f"channel {ch}" else label)
    have = [s.n for s in sigs if s]
    if not have:
        raise ValueError("no sample data in the file")
    n = min(have)
    depth = session.get("SamplingDepth", "")
    if depth.isdigit() and 0 < int(depth) < n:          # blocks run past the depth with junk
        n = int(depth)                                   # (toggling every sample at the end)
    empty = A.Signal(0, np.zeros(0, np.int32), n)
    with_data = [c for c, s in enumerate(sigs) if s]
    enabled = [c["id"] for c in chset if c.get("enable")] or with_data
    sigs = [A.Signal(s.l0, s.e[s.e < n], n) if s else empty for s in sigs]
    trig = None
    if "vernier.ini" in names:
        m = re.search(r"^Trigger,[^,]*,(\d+)", z.read("vernier.ini").decode("utf-8", "replace"), re.M)
        trig = int(m.group(1)) if m else None
    decoders = []
    for name in names:
        if "/" not in name and name.isdigit():
            try:
                decoders.append(json.loads(z.read(name)))
            except ValueError:
                pass
    thr = sd.get("thresholdLevel")
    if trig is None and session.get("TriggerSamplingDepth", "").isdigit() and int(session["TriggerSamplingDepth"]):
        trig = int(int(session["TriggerSamplingDepth"]) / rate * 1e9)      # pre-trigger depth
    return AtkdlFile(rate, sigs, sorted(set(enabled) | set(with_data)), ch_names,
                     float(thr) if thr is not None else None, trig, decoders, sd, session, when)


# --- decoders ---------------------------------------------------------------------------

def _opts(d: dict) -> tuple[dict, dict]:
    ch = {c["id"]: c.get("value") for c in d.get("channels", []) + d.get("opt_channels", [])}
    ch = {k: int(v) for k, v in ch.items() if v not in (None, "", "-", "-1")}
    return ch, {o["id"]: o.get("value") for o in d.get("options", [])}


def to_our_decoder(entry: dict) -> dict | None:
    """One ATK-Logic decoder file → an atk.analysis decoder config (or None if unsupported)."""
    for key, d in entry.items():
        if key == "main" or not isinstance(d, dict) or "main" not in d:
            continue
        pid, name = d["main"].get("id"), d["main"].get("name") or key
        ch, o = _opts(d)
        fmt = {"hex": "hex", "dec": "dec", "bin": "bin", "ascii": "ascii"}.get(
            o.get("format") or o.get("packets_format"), "hex")
        if pid == "uart" and ch:
            return {"type": "uart", "name": name, "ch": {r: ch[r] for r in ("rx", "tx") if r in ch},
                    "baud": int(float(o.get("baudrate", 115200))), "data_bits": int(o.get("data_bits", 8)),
                    "parity": o.get("parity", "none"), "stop_bits": float(o.get("stop_bits", 1)),
                    "msb_first": o.get("bit_order") == "msb-first", "fmt": fmt,
                    "invert": "yes" in (o.get("invert_rx"), o.get("invert_tx"))}
        if pid == "i2c" and {"scl", "sda"} <= ch.keys():
            return {"type": "i2c", "name": name, "ch": {"scl": ch["scl"], "sda": ch["sda"]}, "fmt": fmt}
        if pid == "spi" and "clk" in ch:
            return {"type": "spi", "name": name, "ch": {r: ch[r] for r in ("clk", "mosi", "miso", "cs") if r in ch},
                    "cpol": int(o.get("cpol", 0)), "cpha": int(o.get("cpha", 0)),
                    "bits": int(o.get("wordsize", 8)),
                    "order": "lsb" if o.get("bitorder") == "lsb-first" else "msb",
                    "cs_pol": "high" if o.get("cs_polarity") == "active-high" else "low", "fmt": fmt}
        if pid == "can" and "can_rx" in ch:
            sp = float(o.get("sample_point", 75))
            return {"type": "can", "name": name, "ch": {"rx": ch["can_rx"]},
                    "bitrate": int(float(o.get("nominal_bitrate", 500000))),
                    "sample_point": sp / 100 if sp > 1 else sp, "fmt": fmt}
        if pid == "rgb_led_ws281x" and "din" in ch:
            return {"type": "ws2812", "name": name, "ch": {"data": ch["din"]}, "order": o.get("colors", "GRB")}
        if pid in ("onewire_link", "onewire_network") and "owr" in ch:
            return {"type": "onewire", "name": name, "ch": {"data": ch["owr"]}, "fmt": fmt}
    return None


def to_sigrok_decoder(entry: dict) -> dict | None:
    """One ATK-Logic decoder file → a "sigrok" decoder config (the stored ids, channels, options)."""
    main = entry.get("main") or {}
    names = [main.get("first")] + list(main.get("second") or [])
    ids, ch, opts = [], {}, {}
    for i, nm in enumerate(n for n in names if n):
        d = entry.get(nm)
        if not isinstance(d, dict) or "main" not in d:
            return None
        ids.append(d["main"]["id"])
        c, o = _opts(d)
        if i == 0:
            ch = c
        opts.update({k: v for k, v in o.items() if v is not None})
    if not ids or not ch:
        return None
    return {"type": "sigrok", "name": main.get("showText") or names[0], "ids": ids, "ch": ch, "options": opts}


# --- writing ------------------------------------------------------------------------------

def _block_bits(sig: A.Signal, start: int, count: int) -> np.ndarray:
    """count samples of sig from start as packed bytes (LSB first)."""
    lo, hi = np.searchsorted(sig.e, [start, start + count])
    lvl = int(sig.l0 ^ (lo & 1))
    d = np.zeros(count + 1, np.int8)
    np.add.at(d, sig.e[lo:hi].astype(np.int64) - start, 1)
    bits = ((np.cumsum(d[:count]) + lvl) & 1).astype(np.uint8)
    return np.packbits(bits, bitorder="little")


def write_atkdl(dst, signals: list, rate: int, enabled: list[int] | None = None,
                names: list[str] | None = None, threshold_v: float = 1.6,
                trigger_sample: int | None = None, model: str = "DL16 Plus", t: float | None = None):
    """Write a capture as an .atkdl file (dst: path or file object). t: capture time (Unix s)."""
    n = min(s.n for s in signals)
    enabled = list(range(NCH)) if enabled is None else sorted(enabled)
    chset = [{"enable": c in enabled, "id": c, "triggerType": 0} for c in range(NCH)]
    sd = {"RLE": False, "intervalTime": 0, "isBuffer": True, "model": 0, "selectHzIndex": 0,
          "selectThresholdLevelIndex": 0, "selectTimeIndex": 0, "setHz": int(rate),
          "setTime": n / rate * 1e3, "thresholdLevel": threshold_v,
          "triggerPosition": round(100 * (trigger_sample or 0) / n) if n else 0}
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for c in range(NCH):
            label = (names[c] if names else "") or f"Channel {c}"
            lines = [label, "0", str(n if c in enabled else 0)] + ["0,0"] * 320
            z.writestr(f"{c}/channel.ini", "\n".join(lines) + "\n")
            if c not in enabled:
                continue
            s = signals[c]
            for k in range(-(-n // BLOCK_SAMPLES)):
                cnt = min(BLOCK_SAMPLES, n - k * BLOCK_SAMPLES)
                p = _block_bits(s, k * BLOCK_SAMPLES, cnt)
                if len(p) < BLOCK:                # pad with the last level, as the vendor app does
                    p = np.concatenate([p, np.full(BLOCK - len(p), 0xFF if p[-1] >> 7 else 0, np.uint8)])
                z.writestr(f"{c}/0-{k}.bin", p.tobytes())
        z.writestr("set.ini", f"[{model}]\nisFirst=false\nisInstantly=false\nisOne=true\n"
                              f"isSimpleTrigger=true\nchannelsSet={json.dumps(chset, separators=(',', ':'))}\n"
                              f"settingData={json.dumps(sd, separators=(',', ':'))}\n")
        date = datetime.fromtimestamp(t if t is not None else time.time()).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        root = [f"SessionName={model}", f"SamplingFrequency={rate / 1000:g}", f"SamplingDepth={n}",
                f"TriggerSamplingDepth={int(trigger_sample or 0)}", f"CollectDate={date}"]
        z.writestr("channel.ini", "\n".join(root) + "\n")
        if trigger_sample is not None:
            z.writestr("vernier.ini", f"Trigger,ff26a3d9,{int(round(trigger_sample / rate * 1e9))},\r\n")
