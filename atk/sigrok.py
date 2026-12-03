"""
atk.sigrok — run sigrok protocol decoders (libsigrokdecode `pd.py` files) on our edge lists.

The decoders are not shipped here: they come from an installed libsigrokdecode (e.g. with
PulseView: /usr/share/libsigrokdecode/decoders) or $SIGROKDECODE_DIR. libsigrokdecode itself
embeds its own Python, so instead this module provides a small pure-Python stand-in for its
`sigrokdecode` module (API version 3: wait() conditions, put(), register(), samplenum,
matched, has_channel(), metadata()) and feeds the decoders from atk.analysis.Signal objects.

    from atk import sigrok
    sigrok.list_decoders()                                   # id, name, channels, options …
    ann = sigrok.decode(signals, rate, ["uart"], {"rx": 0}, {"baudrate": 115200})
    ann = sigrok.decode(signals, rate, ["i2c", "eeprom24xx"], {"scl": 7, "sda": 6})

Annotations come back in the atk.analysis format ({s, e, row, text, val, kind}). Stacked
decoders (a list of ids) receive the OUTPUT_PYTHON data of the one below.
"""
from __future__ import annotations

import importlib, os, re, sys, types, warnings
from bisect import bisect_left, bisect_right

import numpy as np

# Searched in this order; a decoder id is taken from the first folder that has it. The
# standard libsigrokdecode set comes before ATK-Logic's copy (208 decoders, but modified: other
# row names and extra "ATK signs" annotations), which adds 96 decoders such as MIPI DSI, SDIO.
SEARCH_PATH = [p for p in (os.environ.get("SIGROKDECODE_DIR"),
                           "/usr/share/libsigrokdecode/decoders",
                           "/usr/local/share/libsigrokdecode/decoders",
                           "/opt/apps/atk-logic/decoders") if p]

OUTPUT_ANN, OUTPUT_PYTHON, OUTPUT_BINARY, OUTPUT_META, OUTPUT_LOGIC = range(5)
SRD_CONF_SAMPLERATE = 10000


class _EndOfData(Exception):
    """Raised inside wait() when no more samples match; ends decode()."""


class Decoder:
    """Base class the decoders derive from (sigrokdecode.Decoder)."""
    api_version = 3
    options = ()
    channels = ()
    optional_channels = ()
    annotations = ()
    annotation_rows = ()

    # --- API used by the decoders ---------------------------------------------------------
    def register(self, output_type, proto_id=None, meta=None):
        self._outputs.append(output_type)
        return len(self._outputs) - 1

    def put(self, ss, es, output_id, data):
        kind = self._outputs[output_id] if 0 <= output_id < len(self._outputs) else None
        if kind == OUTPUT_ANN:
            self._runner._ann(self, int(ss), int(es), data)
        elif kind == OUTPUT_PYTHON:
            self._runner._forward(self, int(ss), int(es), data)

    def has_channel(self, index):
        return self._chmap[index] is not None

    def wait(self, conds=None):
        return self._runner._wait(self, conds)


def _module():
    m = types.ModuleType("sigrokdecode")
    m.Decoder = Decoder
    for k, v in dict(OUTPUT_ANN=OUTPUT_ANN, OUTPUT_PYTHON=OUTPUT_PYTHON, OUTPUT_BINARY=OUTPUT_BINARY,
                     OUTPUT_META=OUTPUT_META, OUTPUT_LOGIC=OUTPUT_LOGIC,
                     SRD_CONF_SAMPLERATE=SRD_CONF_SAMPLERATE).items():
        setattr(m, k, v)
    return m


def _dirs() -> list[str]:
    out = [p for p in SEARCH_PATH if os.path.isdir(p)]
    if not out:
        raise FileNotFoundError("no sigrok decoders found — install libsigrokdecode (e.g. with "
                                "PulseView) or set SIGROKDECODE_DIR")
    return out


def _decoders_dir() -> str:
    return _dirs()[0]


_FOLDERS: dict = {}


def _folders(d: str) -> dict:
    """Decoder id → folder in d (ids can differ from folder names: MIPI_DSI in mipi_dsi/)."""
    if d not in _FOLDERS:
        m = {}
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f, "pd.py")
            if os.path.isfile(p) and f != "common":
                hit = re.search(r"^\s+id\s*=\s*['\"]([^'\"]+)['\"]",
                                open(p, encoding="utf-8", errors="replace").read(), re.M)
                m[hit.group(1) if hit else f] = f
        _FOLDERS[d] = m
    return _FOLDERS[d]


def _where(pid: str) -> tuple[str, str]:
    """(folder path, package name) of decoder id pid, first match in SEARCH_PATH order."""
    for d in _dirs():
        f = _folders(d).get(pid) or (pid if os.path.isfile(os.path.join(d, pid, "pd.py")) else None)
        if f:
            return d, f
    raise ModuleNotFoundError(f"no sigrok decoder {pid!r}")


def _load_common():
    """The decoders' shared "common" package, from the folder whose helpers are the newest: the
    vendor's srdhelper has bitpack_lsb/msb and the enum helpers that its decoders (ir_sirc, …)
    import; the standard decoders work with it too."""
    if "common" in sys.modules:
        return
    import importlib.util
    best = None
    for d in _dirs():
        m = os.path.join(d, "common", "srdhelper", "mod.py")
        if os.path.isfile(m):
            score = open(m, encoding="utf-8", errors="replace").read().count("\ndef ")
            if best is None or score > best[0]:
                best = (score, d)
    if best:
        p = os.path.join(best[1], "common")
        spec = importlib.util.spec_from_file_location("common", os.path.join(p, "__init__.py"),
                                                      submodule_search_locations=[p])
        mod = importlib.util.module_from_spec(spec)
        sys.modules["common"] = mod
        spec.loader.exec_module(mod)


def _load(pid: str):
    d, folder = _where(pid)
    real = sys.modules.get("sigrokdecode")
    if real is None or not hasattr(real, "_atk_shim"):
        sys.modules["sigrokdecode"] = _module()
        sys.modules["sigrokdecode"]._atk_shim = True
    key = f"_atk_srd_{abs(hash(d)) % 10**8}_{folder}"
    if key in sys.modules:
        return sys.modules[key].Decoder
    # import pd.py as its own module; the decoder's folder (for relative imports such as
    # "from .lists import *") and its "common" package resolve through sys.path / the package
    import importlib.util
    if d not in sys.path:
        sys.path.append(d)
    _load_common()
    spec = importlib.util.spec_from_file_location(
        f"{key}_pkg", os.path.join(d, folder, "__init__.py"),
        submodule_search_locations=[os.path.join(d, folder)])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[f"{key}_pkg"] = pkg
    with warnings.catch_warnings():                       # old escape sequences in some pd.py
        warnings.simplefilter("ignore", SyntaxWarning)
        spec.loader.exec_module(pkg)
        pspec = importlib.util.spec_from_file_location(f"{key}_pkg.pd", os.path.join(d, folder, "pd.py"))
        mod = importlib.util.module_from_spec(pspec)
        sys.modules[f"{key}_pkg.pd"] = mod
        pspec.loader.exec_module(mod)
    sys.modules[key] = mod
    return mod.Decoder


_LIST: list | None = None


def available() -> bool:
    try:
        _decoders_dir()
        return True
    except FileNotFoundError:
        return False


def list_decoders() -> list[dict]:
    """Installed decoders that work on logic channels or stack on another decoder (cached)."""
    global _LIST
    if _LIST is not None:
        return _LIST
    out, seen = [], set()
    for d in _dirs():
        for pid in _folders(d):
            if pid in seen:
                continue
            seen.add(pid)
            try:
                cls = _load(pid)
            except Exception:                              # noqa: BLE001 — skip broken decoders
                continue
            out.append({"id": cls.id, "source": d, "name": cls.name, "longname": getattr(cls, "longname", ""),
                        "inputs": list(getattr(cls, "inputs", [])), "outputs": list(getattr(cls, "outputs", [])),
                        "channels": [c["id"] for c in cls.channels],
                        "optional_channels": [c["id"] for c in cls.optional_channels],
                        "options": {o["id"]: o.get("default") for o in cls.options},
                        "option_values": {o["id"]: list(o["values"]) for o in cls.options if "values" in o}})
    out.sort(key=lambda x: x["id"].lower())
    _LIST = out
    return out


class _Runner:
    def __init__(self, signals, rate, ids, channels, options, row_prefix, start=0, end=None, bits=False):
        self.signals, self.rate, self.out, self.bits = signals, rate, [], bits
        self.prefix = row_prefix
        self.stack = []
        n = min(s.n for s in signals)
        self.n = n if end is None else max(0, min(n, int(end)))
        self._start, self._E = max(0, int(start)), {}
        for i, pid in enumerate(ids):
            cls = _load(pid)
            inst = cls.__new__(cls)
            inst._runner, inst._outputs = self, []
            opts = {o["id"]: o.get("default") for o in cls.options}
            for k, v in (options or {}).items():
                if k in opts:
                    d = opts[k]
                    opts[k] = type(d)(v) if isinstance(d, (int, float)) and not isinstance(v, type(d)) else v
            inst.options = opts
            all_ch = list(cls.channels) + list(cls.optional_channels)
            inst._chmap = [((channels or {}).get(c["id"]) if i == 0 else None) for c in all_ch]
            if i == 0:
                missing = [c["id"] for c in cls.channels if (channels or {}).get(c["id"]) is None]
                if missing:
                    raise ValueError(f"{pid}: channel(s) {', '.join(missing)} not assigned")
            inst.samplenum = 0
            inst.matched = None
            inst._cur = int(start) - 1
            inst.samplenum = max(0, int(start))
            rows = {}
            for r in getattr(cls, "annotation_rows", ()):
                for c in r[2]:
                    rows[c] = r[1]
            inst._rows = rows
            inst.__init__()
            self.stack.append(inst)                       # before start(): some decoders put() there
            if hasattr(inst, "metadata"):
                try:
                    inst.metadata(SRD_CONF_SAMPLERATE, int(rate))
                except Exception:                          # noqa: BLE001
                    pass
            if hasattr(inst, "start"):
                inst.start()

    # --- output -------------------------------------------------------------------------
    def _ann(self, inst, ss, es, data):
        cls_idx, texts = data[0], data[1]
        if not texts or texts[0] in ("%d", "") or str(texts[0]).startswith("color:"):
            return
        ann_id = inst.annotations[cls_idx][0] if cls_idx < len(inst.annotations) else str(cls_idx)
        row = inst._rows.get(cls_idx) or (inst.annotations[cls_idx][1] if cls_idx < len(inst.annotations) else "")
        low = ann_id.lower()
        first = str(texts[0]).lower() if texts else ""
        kind = "err" if ("err" in low or "warn" in low) else \
            "ctrl" if any(k in low for k in ("bit", "start", "stop", "ack", "idle", "break", "sof", "eof")) \
            or first.endswith(" bit") or first in ("start", "stop", "ack", "nack") else "data"
        if "atk sign" in row.lower() or (not self.bits and ("bit" in row.lower() or row.lower() in ("symbols", "raw"))):
            return
        stacked = inst is not self.stack[0] and not self.prefix.startswith(inst.name)
        name = f"{inst.name} · {row}" if stacked else row
        self.out.append({"s": ss, "e": max(es, ss + 1), "row": f"{self.prefix}{name}",
                         "text": str(texts[0]) if texts else "", "texts": [str(t) for t in texts],
                         "val": None, "kind": kind, "ann": ann_id})

    def _forward(self, inst, ss, es, data):
        i = self.stack.index(inst)
        if i + 1 < len(self.stack):
            nxt = self.stack[i + 1]
            nxt.samplenum = ss
            nxt.decode(ss, es, data)

    # --- wait() ---------------------------------------------------------------------------
    # Edges of the used channels inside the window as Python lists: bisect on lists is much
    # cheaper per call than numpy on scalars.
    def _chan(self, c):
        d = self._E.get(c)
        if d is None:
            sig = self.signals[c]
            e = sig.e[(sig.e >= self._start) & (sig.e < self.n)]
            base = int(sig.l0 ^ (int(np.searchsorted(sig.e, self._start, side="left")) & 1))
            d = self._E[c] = (e.tolist(), base)          # base = level just before the window
        return d

    def _level(self, inst, ch, t):
        e, base = self._chan(inst._chmap[ch])
        return base ^ (bisect_right(e, t) & 1)

    def _pins(self, inst, t):
        return tuple(0 if c is None else self._level(inst, i, t) for i, c in enumerate(inst._chmap))

    def _next_edge(self, inst, ch, t, kind):
        """First edge sample ≥ t of channel ch matching r/f/e, or None."""
        e, base = self._chan(inst._chmap[ch])
        i = bisect_left(e, t)
        if i >= len(e):
            return None
        if kind == "e":
            return e[i]
        want = 1 if kind == "r" else 0
        if base ^ ((i + 1) & 1) != want:                  # rising / falling alternate
            i += 1
        return e[i] if i < len(e) else None

    def _edge_at(self, inst, ch, t):
        """Level after an edge exactly at t, or None if there is no edge at t."""
        e, base = self._chan(inst._chmap[ch])
        i = bisect_left(e, t)
        return base ^ ((i + 1) & 1) if i < len(e) and e[i] == t else None

    def _match_at(self, inst, cond, t) -> bool:
        for k, v in cond.items():
            if k == "skip" or inst._chmap[k] is None:
                continue
            if v in ("l", "h"):
                if self._level(inst, k, t) != (v == "h"):
                    return False
                continue
            lvl = self._edge_at(inst, k, t)
            if v == "s":
                if lvl is not None:
                    return False
            elif lvl is None or (v == "r" and not lvl) or (v == "f" and lvl):
                return False
        return True

    def _first(self, inst, cond, start):
        """Earliest sample ≥ start where the condition dict holds."""
        if "skip" in cond:
            t = inst._cur + int(cond["skip"])
            return t if t < self.n else None
        chans = [k for k in cond if inst._chmap[k] is not None]
        if not chans:                                       # only unassigned channels: never
            return None
        edges = [k for k in chans if cond[k] in ("r", "f", "e")]
        if len(chans) == 1 and edges:                       # the common case: one edge
            t = self._next_edge(inst, edges[0], start, cond[edges[0]])
            return t if t is not None and t < self.n else None
        t = start
        while t < self.n:
            if edges:
                t = self._next_edge(inst, edges[0], t, cond[edges[0]])
                if t is None:
                    return None
            if self._match_at(inst, cond, t):
                return t if t < self.n else None
            if edges:
                t += 1
                continue
            # levels only: jump to the next edge of a channel that is wrong now
            nxt = []
            for k in chans:
                if cond[k] in ("l", "h") and self._level(inst, k, t) != (cond[k] == "h"):
                    e = self._next_edge(inst, k, t + 1, "e")
                    if e is None:
                        return None
                    nxt.append(e)
                elif cond[k] == "s":
                    nxt.append(t + 1)
            t = max(nxt) if nxt else t + 1
        return None

    def _wait(self, inst, conds):
        if not conds:
            conds = ({"skip": 1},)
        elif isinstance(conds, dict):
            conds = (conds,)
        start = inst._cur + 1
        hits = [self._first(inst, c, start) for c in conds]
        valid = [h for h in hits if h is not None]
        if not valid:
            raise _EndOfData
        t = min(valid)
        inst._cur = t
        inst.samplenum = t
        inst.matched = tuple(h == t for h in hits)
        return self._pins(inst, t)

    def run(self):
        try:
            self.stack[0].decode()
        except _EndOfData:
            pass
        return self.out


def decode(signals, rate: float, ids, channels: dict, options: dict | None = None,
           row_prefix: str = "", start: int = 0, end: int | None = None, bits: bool = False) -> list[dict]:
    """Run one decoder (ids = "uart") or a stack (["i2c", "eeprom24xx"]) on 16 Signals.
    channels: decoder channel id → our channel index; options: decoder options (all
    decoders of the stack share the dict; unknown keys are ignored). start/end: sample window —
    the decoders run in Python, about 1–2 µs per edge plus their own work, so limit long,
    busy captures (≈ 650 k edges/s). bits: keep bit-level rows (hidden by default).
    Rows are named "<row>" for the first decoder and "<decoder> · <row>" for stacked ones."""
    ids = [ids] if isinstance(ids, str) else list(ids)
    ann = _Runner(signals, rate, ids, channels, options, row_prefix, start, end, bits).run()
    ann.sort(key=lambda a: a["s"])
    return ann
