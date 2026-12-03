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

# Searched in this order; a decoder id is taken from the first folder that has it. Your own
# decoders (CUSTOM_DIR, see docs/custom-decoders.md) come first, then the standard
# libsigrokdecode set, then ATK-Logic's copy (208 decoders, but modified: other row names and
# extra "ATK signs" annotations), which adds 96 decoders such as MIPI DSI, SDIO.
CUSTOM_DIR = os.environ.get("ATK_DECODERS") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "decoders")
# ATK-Logic's decoder folder: $ATK_LOGIC_DIR/decoders (Windows / macOS: where it is installed)
VENDOR_DIR = os.path.join(os.environ["ATK_LOGIC_DIR"], "decoders") if os.environ.get("ATK_LOGIC_DIR") \
    else "/opt/apps/atk-logic/decoders"
SEARCH_PATH = [p for p in (os.environ.get("SIGROKDECODE_DIR"), CUSTOM_DIR,
                           "/usr/share/libsigrokdecode/decoders",
                           "/usr/local/share/libsigrokdecode/decoders",
                           "/opt/homebrew/share/libsigrokdecode/decoders",                 # macOS
                           "/Applications/PulseView.app/Contents/share/libsigrokdecode/decoders",
                           r"C:\Program Files\sigrok\PulseView\share\libsigrokdecode\decoders",  # Windows
                           VENDOR_DIR) if p]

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
        if ss is None or es is None:                      # (some decoders before their first frame)
            return
        kind = self._outputs[output_id] if 0 <= output_id < len(self._outputs) else None
        if kind == OUTPUT_ANN:
            self._runner._ann(self, int(ss), int(es), data)
        elif kind == OUTPUT_PYTHON:
            self._runner._forward(self, int(ss), int(es), data)

    def has_channel(self, index):
        return 0 <= index < len(self._chmap) and self._chmap[index] is not None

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
    if not best:
        return

    def package(name, p):
        spec = importlib.util.spec_from_file_location(name, os.path.join(p, "__init__.py"),
                                                      submodule_search_locations=[p])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    root = os.path.join(best[1], "common")
    package("common", root)
    # the other folders' helpers fill the gaps: the standard sdcard has card_status, which the
    # vendor's copy lacks; names the newest folder defines win
    subs = {}
    for k, d in enumerate([best[1]] + [d for d in _dirs() if d != best[1]]):
        c = os.path.join(d, "common")
        if not os.path.isdir(c):
            continue
        for sub in sorted(os.listdir(c)):
            if not os.path.isfile(os.path.join(c, sub, "__init__.py")):
                continue
            try:
                if k == 0:
                    subs[sub] = importlib.import_module(f"common.{sub}")
                    continue
                alt = f"_atk_common_{k}"
                if alt not in sys.modules:
                    package(alt, c)
                m = importlib.import_module(f"{alt}.{sub}")
            except Exception:                               # noqa: BLE001 — a broken helper
                continue
            if sub not in subs:
                subs[sub] = m
                sys.modules[f"common.{sub}"] = m
                continue
            for name in dir(m):
                if not name.startswith("__") and not hasattr(subs[sub], name):
                    setattr(subs[sub], name, getattr(m, name))
    h = subs.get("srdhelper")
    if h is not None and not hasattr(h, "format_data"):
        h.format_data = _format_data                  # used by tmc, tm1637, bh1750 … (ATK-Logic)


def _format_data(data, radix="Hex"):
    """common.srdhelper.format_data of the decoders ATK-Logic ships (not in its common/)."""
    r = str(radix).lower()
    if data is None:
        return ""
    if r.startswith("dec"):
        return f"{data:d}"
    if r.startswith("oct"):
        return f"0o{data:o}"
    if r.startswith("bin"):
        return f"0b{data:08b}"
    return f"0x{data:02X}"


def _copies(pid: str) -> list[str]:
    """Folders that have decoder pid, in SEARCH_PATH order."""
    return [d for d in _dirs() if pid in _folders(d) or os.path.isfile(os.path.join(d, pid, "pd.py"))]


def _load(pid: str, d: str | None = None):
    """Decoder class of id pid, from the first folder that has it (or from folder d)."""
    if pid == "ir_irmp":
        _preload_irmp()
    if d is None:
        d, folder = _where(pid)
    else:
        folder = _folders(d).get(pid) or pid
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
_BROKEN: dict = {}            # decoder id → why it didn't load (shown for custom decoders)


def available() -> bool:
    try:
        _decoders_dir()
        return True
    except FileNotFoundError:
        return False


def _origin(d: str) -> str:
    if os.path.abspath(d) == os.path.abspath(CUSTOM_DIR):
        return "custom"
    return "atk-logic" if os.path.abspath(d) == os.path.abspath(VENDOR_DIR) else "sigrok"


LIBIRMP = os.environ.get("ATK_LIBIRMP") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib", "libirmp.so")


def _preload_irmp() -> bool:
    """Load libirmp.so for ir_irmp: from the system, or the one tools/irmp/build_irmp.sh built
    (lib/libirmp.so, $ATK_LIBIRMP). Loaded globally, the decoder's own dlopen("libirmp.so")
    finds it by its soname."""
    import ctypes, ctypes.util
    if ctypes.util.find_library("irmp"):
        return True
    if os.path.isfile(LIBIRMP):
        try:
            ctypes.CDLL(LIBIRMP, mode=ctypes.RTLD_GLOBAL)
            return True
        except OSError:
            return False
    return False


def _needs(pid: str) -> str | None:
    """A native library the decoder loads, if it is missing (ir_irmp → libirmp.so)."""
    if pid == "ir_irmp" and not _preload_irmp():
        return "libirmp.so — build it with tools/irmp/build_irmp.sh"
    return None


def list_decoders() -> list[dict]:
    """Installed decoders (cached): id, name, longname, inputs/outputs, channels, options;
    kind "base" (reads logic channels) or "upper" (stacks on another decoder) with the shortest
    "chain" of ids from a base decoder up to it; origin "custom" / "sigrok" / "atk-logic";
    needs: a missing native library, else None."""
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
            except Exception as e:                         # noqa: BLE001 — skip broken decoders
                import traceback
                tb = [f for f in traceback.extract_tb(e.__traceback__) if f.filename.startswith(d)]
                where = f" ({os.path.relpath(tb[-1].filename, d)}:{tb[-1].lineno})" if tb else ""
                if isinstance(e, SyntaxError) and e.filename:
                    where = f" ({os.path.relpath(e.filename, d)}:{e.lineno})"
                _BROKEN[pid] = f"{type(e).__name__}: {e}{where}"
                continue
            outs = list(getattr(cls, "outputs", []))
            for other in _copies(pid)[1:]:              # a stack may need another copy's output
                try:                                      # (ATK-Logic's can/ps2/dmx512 feed
                    outs += [o for o in getattr(_load(pid, other), "outputs", []) if o not in outs]
                except Exception:                         # noqa: BLE001 — upper layers)
                    pass
            ins = list(getattr(cls, "inputs", []))
            out.append({"id": cls.id, "source": d, "folder": _folders(d).get(pid, pid),
                        "origin": _origin(d), "name": cls.name,
                        "longname": getattr(cls, "longname", ""), "desc": getattr(cls, "desc", ""),
                        "tags": list(getattr(cls, "tags", [])),
                        "kind": "base" if "logic" in ins else "upper",
                        "inputs": ins, "outputs": outs,
                        "channels": [c["id"] for c in cls.channels],
                        "optional_channels": [c["id"] for c in cls.optional_channels],
                        "options": {o["id"]: o.get("default") for o in cls.options},
                        "option_values": {o["id"]: list(o["values"]) for o in cls.options if "values" in o},
                        "option_desc": {o["id"]: o.get("desc", "") for o in cls.options},
                        "channel_desc": {c["id"]: c.get("desc") or c.get("name", "")
                                         for c in list(cls.channels) + list(cls.optional_channels)},
                        "needs": _needs(cls.id)})
    out.sort(key=lambda x: x["id"].lower())
    by = {x["id"]: x for x in out}
    for x in out:
        x["chain"] = [x["id"]] if x["kind"] == "base" else _chain(x["id"], by)
    _LIST = out
    return out


def _chain(pid: str, by: dict) -> list[str] | None:
    """Shortest stack base → … → pid (breadth first; a producer named like the data it makes,
    e.g. i2c for "i2c", is preferred)."""
    from collections import deque
    q, seen = deque([[pid]]), {pid}
    while q:
        path = q.popleft()
        if len(path) > 6:
            break
        top = by[path[0]]
        if top["kind"] == "base":
            return path
        for need in top["inputs"]:
            prods = [x for x in by.values() if need in x["outputs"] and x["id"] not in seen]
            prods.sort(key=lambda x: (x["id"] != need, x["kind"] != "base", x["origin"] == "custom", x["id"]))
            for x in prods:
                seen.add(x["id"])
                q.append([x["id"]] + path)
    return None


def source(pid: str, limit: int = 200_000) -> dict:
    """The Python files of decoder pid (pd.py, __init__.py, helpers): {id, path, origin, files}."""
    d, folder = _where(pid)
    path = os.path.join(d, folder)
    files, total = {}, 0
    for f in sorted(os.listdir(path), key=lambda f: (f != "pd.py", f != "__init__.py", f)):
        if f.endswith(".py") and total < limit:
            text = open(os.path.join(path, f), encoding="utf-8", errors="replace").read()
            files[f] = text[:limit - total]
            total += len(files[f])
    return {"id": pid, "path": path, "origin": _origin(d), "files": files}


def chain_for(pid: str) -> list[str]:
    """The stack to run for decoder pid: [pid] for a base decoder, e.g. ["i2c", "eeprom24xx"]
    for eeprom24xx."""
    info = next((x for x in list_decoders() if x["id"] == pid), None)
    if info is None:
        raise ValueError(f"no sigrok decoder {pid!r}")
    if not info["chain"]:
        raise ValueError(f"{pid}: no decoder produces its input ({', '.join(info['inputs'])})")
    return list(info["chain"])


def complete_stack(ids: list[str]) -> list[str]:
    """ids with the lower layers added when it starts above logic level (["eeprom24xx"] →
    ["i2c", "eeprom24xx"], ["udp"] → ["nrzi", "4b5b", "ethernet", "ipv4", "udp"])."""
    ids = [i for i in ids if i]
    if not ids:
        return ids
    info = next((x for x in list_decoders() if x["id"] == ids[0]), None)
    if info is not None and info["kind"] == "upper":
        return chain_for(ids[0])[:-1] + ids
    return ids


def reload() -> list[dict]:
    """Forget the cached decoder list and loaded decoders (after adding or editing one in
    CUSTOM_DIR) and list again."""
    global _LIST
    _LIST = None
    _FOLDERS.clear()
    _BROKEN.clear()
    for k in [k for k in sys.modules if k.startswith("_atk_srd_")]:
        del sys.modules[k]
    return list_decoders()


class _Runner:
    def __init__(self, signals, rate, ids, channels, options, row_prefix, start=0, end=None, bits=False):
        self.signals, self.rate, self.out, self.bits = signals, rate, [], bits
        self.prefix = row_prefix
        self.stack = []
        n = min(s.n for s in signals)
        self.n = n if end is None else max(0, min(n, int(end)))
        self._start, self._E = max(0, int(start)), {}
        classes = [_load(pid) for pid in ids]
        for i in range(len(ids) - 1):                     # the copy whose output the next one takes
            need = set(getattr(classes[i + 1], "inputs", []))
            if need and not need & set(getattr(classes[i], "outputs", [])):
                for d in _copies(ids[i])[1:]:
                    c = _load(ids[i], d)
                    if need & set(getattr(c, "outputs", [])):
                        classes[i] = c
                        break
        for i, pid in enumerate(ids):
            cls = classes[i]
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

    def _has(self, inst, k) -> bool:
        """Channel index k is assigned (indices past the decoder's channels never are)."""
        return isinstance(k, int) and 0 <= k < len(inst._chmap) and inst._chmap[k] is not None

    def _match_at(self, inst, cond, t) -> bool:
        for k, v in cond.items():
            if k == "skip" or not self._has(inst, k):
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
        if not cond:                                        # {}: the next sample
            return start if start < self.n else None
        chans = [k for k in cond if self._has(inst, k)]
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
        """Decode; like libsigrokdecode, a decoder that fails keeps what it found until then
        and the failure becomes an error annotation. Debug prints of decoders are dropped."""
        import contextlib, io
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.stack[0].decode()
        except _EndOfData:
            pass
        except Exception as e:                            # noqa: BLE001 — a decoder's own bug
            if not self.out:
                raise
            t = max(a["e"] for a in self.out)
            self.out.append({"s": t, "e": t + 1, "row": f"{self.prefix}errors", "kind": "err", "val": None,
                             "text": f"decoder stopped: {type(e).__name__}: {e}"[:200]})
        return self.out


def decode(signals, rate: float, ids, channels: dict, options: dict | None = None,
           row_prefix: str = "", start: int = 0, end: int | None = None, bits: bool = False) -> list[dict]:
    """Run one decoder (ids = "uart") or a stack (["i2c", "eeprom24xx"]) on 16 Signals.
    channels: decoder channel id → our channel index; options: decoder options (all
    decoders of the stack share the dict; unknown keys are ignored). start/end: sample window —
    the decoders run in Python, about 1–2 µs per edge plus their own work, so limit long,
    busy captures (≈ 650 k edges/s). bits: keep bit-level rows (hidden by default).
    Rows are named "<row>" for the first decoder and "<decoder> · <row>" for stacked ones."""
    import contextlib, io
    ids = complete_stack([ids] if isinstance(ids, str) else list(ids))
    with contextlib.redirect_stdout(io.StringIO()):       # decoders' debug prints
        ann = _Runner(signals, rate, ids, channels, options, row_prefix, start, end, bits).run()
    ann.sort(key=lambda a: a["s"])
    return ann
