"""
webapp.server — web viewer backend for the ATK DL16 Plus logic analyzer.

    source myenv/bin/activate
    python3 -m webapp [--port 8080] [--host 127.0.0.1] [--no-connect] [--open]
    python3 webapp/server.py …                 # same, by path

then browse to http://127.0.0.1:8080

One worker thread owns the USB device (single / continuous capture, disk recording).
The asyncio side serves the UI, a JSON API and a WebSocket that pushes status,
new-capture and log events. Captures are kept as edge lists (atk.analysis.Signal), so
hundreds of 500 ms captures fit easily in memory.
"""
from __future__ import annotations

import argparse, asyncio, io, types, collections, glob, json, os, queue, threading, time, traceback
import webbrowser
from datetime import datetime

import numpy as np
from aiohttp import web, WSMsgType

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:                      # allow `python3 webapp/server.py` as well as `-m webapp`
    _sys.path.insert(0, _ROOT)

from atk import driver as D
from atk import analysis as A
from atk import protocol as P
from atk import atkdl as K
from atk.recordings import (Cap, save_capture, load_capture_file, load_capture_rate, load_capture_enabled,
                            load_capture_truncated, filter_signals,
                            list_recordings, REC_DIR, RATE, DEFAULT_NAMES)

HERE = os.path.dirname(os.path.abspath(__file__))          # webapp/
WEB_DIR = os.path.join(HERE, "static")


# ---------------------------------------------------------------------------
# Capture store
# ---------------------------------------------------------------------------

MAX_EDGES = 300_000_000            # edges kept in memory over all captures (4 bytes each)
MAX_SR_SAMPLES = 400_000_000       # .sr / .bin export expands every sample (2 bytes each)
MAX_INTERVAL_S = 86400.0           # longest pause setting between continuous captures


def next_capture_delay(last_start: float | None, interval_s: float, now: float) -> float:
    """Seconds until the next continuous capture: it starts `interval_s` after the START of the
    previous one (vendor "sampling interval"); 0 = back-to-back, and a capture that took longer
    than the interval is followed immediately."""
    if last_start is None or interval_s <= 0:
        return 0.0
    return max(0.0, last_start + interval_s - now)


class Store:
    def __init__(self, max_caps=200):
        self.lock = threading.Lock()
        self.caps: "collections.OrderedDict[int, Cap]" = collections.OrderedDict()
        self.next_id = 1
        self.max_caps = max_caps
        self.glitch: dict = {}
        self.decode_cache: "collections.OrderedDict[tuple, list]" = collections.OrderedDict()
        self.detect_cache: "collections.OrderedDict[tuple, dict]" = collections.OrderedDict()

    def add(self, t, signals, seq, gap_ms=None, session=None, rate=RATE, enabled=None,
            truncated=False) -> tuple[Cap, list[int]]:
        with self.lock:
            cap = Cap(self.next_id, t, signals, seq, gap_ms, session, rate, enabled, truncated)
            self.next_id += 1
            cap.set_glitch(self.glitch)
            self.caps[cap.id] = cap
            dropped = []
            total = sum(s.nedges for c in self.caps.values() for s in c.raw)
            while len(self.caps) > self.max_caps or (total > MAX_EDGES and len(self.caps) > 1):
                cid, old = self.caps.popitem(last=False)
                total -= sum(s.nedges for s in old.raw)
                dropped.append(cid)
            return cap, dropped

    def get(self, cid: int) -> Cap:
        with self.lock:
            c = self.caps.get(cid)
        if c is None:
            raise web.HTTPNotFound(text=f"capture {cid} not in memory")
        return c

    def all(self) -> list[Cap]:
        with self.lock:
            return list(self.caps.values())

    def clear(self):
        with self.lock:
            self.caps.clear()
            self.decode_cache.clear()
            self.detect_cache.clear()

    def set_glitch(self, glitch: dict):
        with self.lock:
            self.glitch = dict(glitch)
            for c in self.caps.values():
                c.set_glitch(glitch)
            self.decode_cache.clear()
            self.detect_cache.clear()

    def decode(self, cap: Cap, decoders: list[dict], window: tuple[int, int] | None = None) -> list[dict]:
        """Annotations of `decoders` on a capture, cached. window (start, end): the protocol
        library decoders (type "sigrok", slow) decode only that range; ours always all."""
        if window:
            decoders = [dict(d, start=int(window[0]), end=int(window[1]))
                        if d.get("type") == "sigrok" and d.get("start") is None and d.get("end") is None else d
                        for d in decoders]
        key = (cap.id, json.dumps(decoders, sort_keys=True))
        with self.lock:
            if key in self.decode_cache:
                self.decode_cache.move_to_end(key)
                return self.decode_cache[key]
        if any(d.get("type") == "sigrok" for d in decoders):
            # pure-Python decoders hold the GIL for seconds: run them in another process so the
            # server (waveform, status, other decodes) stays responsive
            ann = decode_pool().submit(A.run_decoders, cap.signals, cap.rate, decoders).result()
        else:
            ann = A.run_decoders(cap.signals, cap.rate, decoders)
        with self.lock:
            self.decode_cache[key] = ann
            while len(self.decode_cache) > 256:
                self.decode_cache.popitem(last=False)
        return ann

    def autodetect(self, cap: Cap, channels: list[int], start: int = 0, end: int | None = None,
                   buses: bool = True) -> dict:
        """atk.autodetect.detect() on a capture, JSON-safe, cached per capture + arguments."""
        key = (cap.id, json.dumps([channels, start, end, buses]))
        with self.lock:
            if key in self.detect_cache:
                self.detect_cache.move_to_end(key)
                return self.detect_cache[key]
        from atk import autodetect
        r = jsonable(autodetect.detect(cap.signals, cap.rate, channels, start, end, buses=buses))
        with self.lock:
            self.detect_cache[key] = r
            while len(self.detect_cache) > 64:
                self.detect_cache.popitem(last=False)
        return r

    def forget(self, cid: int | None):
        """Drop cached decoder / detection results of one capture (its signals changed), or of
        all captures with cid None (the decoders changed)."""
        with self.lock:
            for name in ("decode_cache", "detect_cache"):
                c = getattr(self, name)
                setattr(self, name, type(c)((k, v) for k, v in c.items() if cid is not None and k[0] != cid))


_POOL = None
_POOL_LOCK = threading.Lock()


def decode_pool(reset: bool = False):
    """Worker processes for the protocol library decoders (spawned once, reused); reset=True
    starts fresh ones (after the decoder folders were reloaded)."""
    global _POOL
    import concurrent.futures, multiprocessing
    with _POOL_LOCK:
        if reset and _POOL is not None:
            _POOL.shutdown(wait=False, cancel_futures=True)
            _POOL = None
        if _POOL is None:
            _POOL = concurrent.futures.ProcessPoolExecutor(max_workers=2,
                                                           mp_context=multiprocessing.get_context("spawn"),
                                                           initializer=_watch_parent, initargs=(os.getpid(),))
        return _POOL


def _watch_parent(pid: int):
    """In a decode worker: exit when the server process is gone (even if it was killed)."""
    def watch():
        while True:
            time.sleep(1)
            if os.getppid() != pid:
                os._exit(0)
    threading.Thread(target=watch, daemon=True).start()


def jsonable(v):
    """numpy scalars/arrays → Python, dict keys → str, NaN/inf → None (for json.dumps)."""
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [jsonable(x) for x in v]
    if isinstance(v, np.ndarray):
        return [jsonable(x) for x in v.tolist()]
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return float(v) if np.isfinite(v) else None
    return v


# ---------------------------------------------------------------------------
# Device worker
# ---------------------------------------------------------------------------

class Worker(threading.Thread):
    def __init__(self, server: "Server"):
        super().__init__(daemon=True, name="atk-device")
        self.srv = server
        self.q: queue.Queue = queue.Queue()
        self.dev: D.ATK | None = None
        self.state = "disconnected"
        self.message = ""
        self.identity = None
        self.continuous = False
        self.recording: str | None = None
        self.rec_count = 0
        self.seq = 0
        self.last_end: float | None = None
        self.settings = {"rearm": "fast", "keep": "all", "keep_channels": [],
                         "stop_after": 0, "stop_on_activity": False, "max_captures": 200, "interval_s": 0.0,
                         "urbs": 32, "sample_rate": D.SAMPLE_RATE, "depth": D.DEPTH,
                         "threshold_v": P.DEFAULT_THRESHOLD_V,
                         "trigger": {}, "trigger_position": 0.1, "trigger_timeout": 10.0,
                         "channels": [], "rle": False, "glitch": {}, "gapless": False, "roll_chunk_s": 0.5,
                         "keep_uart": {"ch": 1, "baud": 115200, "data": ""},
                         "keep_decoded": {"decoder": None, "match": ""}, "pwm": {"0": None, "1": None}}
        self.stats = {"captures": 0, "skipped": 0, "errors": 0, "cycle_s": None,
                      "coverage": None, "run_start": None, "run_captures": 0}
        self._stop = threading.Event()
        self._roll_warned = False
        self._cycle = collections.deque(maxlen=10)
        self._last_start: float | None = None      # monotonic start of the previous capture of the run
        self._waiting = False                       # continuous run pausing for interval_s

    # -- api -----------------------------------------------------------------
    def post(self, cmd: str, **kw):
        self.q.put((cmd, kw))

    def next_capture_in(self) -> float | None:
        """Seconds until the next capture of a continuous run that is pausing (else None)."""
        if not self.continuous or self.state != "ready" or self.settings["interval_s"] <= 0:
            return None
        d = next_capture_delay(self._last_start, self.settings["interval_s"], time.monotonic())
        return round(d, 3) if d > 0 else None

    def led(self) -> str:
        """The analyzer's LED as it should be now: red = not connected, green = connected,
        blue = capturing (docs/hardware.md)."""
        return {"ready": "green", "capturing": "blue"}.get(self.state, "red")

    def status(self) -> dict:
        return {"state": self.state, "message": self.message, "led": self.led(), "identity": self.identity,
                "device": P.describe_device(self.identity),
                "location": getattr(self.dev, "location", None) or getattr(self.srv, "device", None),
                "continuous": self.continuous, "next_capture_in": self.next_capture_in(),
                "recording": self.recording,
                "rec_count": self.rec_count, "settings": self.settings, "stats": self.stats,
                "rate": self.settings["sample_rate"], "depth": self.settings["depth"],
                "rates": sorted(P.SAMPLE_RATES.values()),
                "limits": {"stream_bits_s": P.STREAM_MAX_BITS_S, "device_bits": P.DEVICE_MEMORY_BITS,
                           "stream_bits": P.MAX_STREAM_BITS, "max_depth": P.MAX_DEPTH,
                           "drain": P.USB_DRAIN_BYTES_S,
                           "max_channels": {str(k): v for k, v in P.MAX_CHANNELS.items()}}}

    def _push_status(self):
        self.srv.publish({"type": "status", **self.status()})

    def _set(self, state, message=""):
        self.state, self.message = state, message
        self._push_status()

    # -- thread ----------------------------------------------------------------
    def run(self):
        while not self._stop.is_set():
            self.step()

    def step(self, poll: float = 0.25):
        """One pass of the worker loop: handle a queued command, or start the next capture of a
        continuous run once its interval has passed. Never blocks longer than `poll` seconds, so
        stop / cancel / settings are handled promptly during a long interval."""
        run = self.continuous and self.state == "ready"
        wait = (next_capture_delay(self._last_start, float(self.settings["interval_s"]), time.monotonic())
                if run else poll)
        if run and wait > 0 and not self._waiting:
            self._waiting = True
            self._push_status()                       # countdown for the UI
        try:
            cmd, kw = self.q.get(timeout=min(wait, poll)) if wait > 0 else self.q.get_nowait()
        except queue.Empty:
            cmd = None
        try:
            if cmd:
                self._handle(cmd, kw)
            elif self.continuous and self.state == "ready":
                if next_capture_delay(self._last_start, float(self.settings["interval_s"]), time.monotonic()) <= 0:
                    self._waiting = False
                    st = self.settings
                    nch = len(st["channels"] or []) or D.NCH
                    if st["gapless"] and not st["rle"] and P.streams(int(st["sample_rate"]), nch):
                        self._roll()
                    else:
                        self._capture(continuous=True)
            elif self._waiting:                         # run ended while pausing (cancel)
                self._waiting = False
                self._push_status()
        except Exception as e:
            self.srv.log(f"worker error: {e}", "error")
            traceback.print_exc()

    def shutdown(self):
        self.continuous = False
        self._stop.set()
        if self.dev:
            try:
                self.dev.close()
            except Exception:
                pass

    # -- commands --------------------------------------------------------------
    def _handle(self, cmd, kw):
        if cmd == "connect":
            self._connect(kw.get("allow_atk", False))
        elif cmd == "disconnect":
            self.continuous = False
            if self.dev:
                self.dev.close()
            self.dev = None
            self._set("disconnected", "closed")
        elif cmd == "capture":
            if self._ensure():
                self._capture(continuous=False)
        elif cmd == "start":
            if self._ensure():
                self.continuous = True
                self.stats.update(run_start=time.time(), run_captures=0)
                self.last_end = None
                self._last_start = None
                self._cycle.clear()                   # cycle / coverage of this run
                self.srv.log("continuous capture started")
                self._push_status()
        elif cmd == "stop":
            if self.continuous:
                self.continuous = False
                self.srv.log("continuous capture stopped")
            self._waiting = False
            self._push_status()
        elif cmd == "settings":
            try:
                kw = self._validate(kw, self.settings)
            except ValueError as e:
                self.srv.log(f"settings rejected: {e}", "error")
                self._push_status()
                return
            new_glitch = "glitch" in kw and kw["glitch"] != self.settings["glitch"]
            for k, v in kw.items():
                if k in self.settings:
                    self.settings[k] = v
            if new_glitch:
                self.srv.store.set_glitch(kw["glitch"])
                self.srv.publish({"type": "reload", "keep": True,
                                  "captures": [c.meta() for c in self.srv.store.all()]})
            if self.dev:
                self.dev.depth = int(self.settings["depth"])
                self.dev.sample_rate = int(self.settings["sample_rate"])
                self.dev.threshold_v = float(self.settings["threshold_v"])
            self.srv.store.max_caps = int(self.settings["max_captures"])
            if self.dev:
                self.dev.rearm = self.settings["rearm"]
            self._push_status()
        elif cmd == "pwm":
            if not self._ensure():
                return
            ch = int(kw.get("channel", 0))
            try:
                if kw.get("stop"):
                    self.dev.pwm_stop(ch)
                    self.settings["pwm"][str(ch)] = None
                    self.srv.log(f"PWM{ch} stopped")
                else:
                    f, d = float(kw["freq"]), float(kw.get("duty", 50))
                    self.dev.pwm(ch, f, d)
                    self.settings["pwm"][str(ch)] = {"freq": f, "duty": d}
                    self.srv.log(f"PWM{ch} started: {f:g} Hz, {d:g} %")
            except (ValueError, D.ATKError) as e:
                self.srv.log(f"PWM rejected: {e}", "error")
            self._push_status()
        elif cmd == "record":
            if kw.get("on"):
                name = datetime.now().strftime("%Y%m%d-%H%M%S")
                path = os.path.join(REC_DIR, name)
                os.makedirs(path, exist_ok=True)
                json.dump({"started": time.time(), "rate": self.settings["sample_rate"],
                           "depth": self.settings["depth"],
                           "names": kw.get("names") or DEFAULT_NAMES},
                          open(os.path.join(path, "session.json"), "w"))
                self.recording, self.rec_count = path, 0
                self.srv.log(f"recording to {path}")
            else:
                if self.recording:
                    self.srv.log(f"recording stopped ({self.rec_count} captures saved)")
                self.recording = None
            self._push_status()

    @staticmethod
    def _validate(kw: dict, cur: dict) -> dict:
        """Normalise `kw`; limits that depend on several settings are checked with `cur`."""
        kw = dict(kw)
        if "rle" in kw:
            kw["rle"] = bool(kw["rle"])
        if "gapless" in kw:
            kw["gapless"] = bool(kw["gapless"])
        if "roll_chunk_s" in kw:
            kw["roll_chunk_s"] = float(kw["roll_chunk_s"])
            if not 0.05 <= kw["roll_chunk_s"] <= 10:
                raise ValueError("roll_chunk_s must be 0.05 … 10 s")
        if "interval_s" in kw:
            kw["interval_s"] = round(float(kw["interval_s"] or 0), 3)
            if not 0 <= kw["interval_s"] <= MAX_INTERVAL_S:
                raise ValueError(f"interval must be 0 … {MAX_INTERVAL_S:g} s")
        if "glitch" in kw:
            kw["glitch"] = {str(int(c)): float(ns) for c, ns in (kw["glitch"] or {}).items() if float(ns) > 0}
            if any(not 0 <= int(c) < D.NCH or not ns <= 1e9 for c, ns in kw["glitch"].items()):
                raise ValueError("glitch filter: channels 0 … 15, width up to 1e9 ns")
        if "keep" in kw and kw["keep"] not in ("all", "activity", "uart", "decoded"):
            raise ValueError(f"unknown keep mode {kw['keep']!r}")
        if "keep_decoded" in kw:
            k = {**cur["keep_decoded"], **(kw["keep_decoded"] or {})}
            dec = k.get("decoder")
            if dec is not None and not (isinstance(dec, dict) and dec.get("type")):
                raise ValueError("keep_decoded.decoder must be a decoder config with a type")
            kw["keep_decoded"] = {"decoder": dec, "match": str(k.get("match") or "")}
        if "keep_uart" in kw:
            u = {**cur["keep_uart"], **(kw["keep_uart"] or {})}
            u = {"ch": int(u["ch"]), "baud": int(u["baud"]), "data": bytes.fromhex(u["data"] or "").hex()}
            if not 0 <= u["ch"] < D.NCH or u["baud"] <= 0:
                raise ValueError("bad serial trigger channel or baud rate")
            kw["keep_uart"] = u
        if "sample_rate" in kw:
            kw["sample_rate"] = int(kw["sample_rate"])
            if kw["sample_rate"] not in P.RATE_INDEX:
                raise ValueError(f"unsupported sample rate {kw['sample_rate']}")
        if "depth" in kw:
            kw["depth"] = max(8, -(-int(kw["depth"]) // 8) * 8)
        if "threshold_v" in kw:
            kw["threshold_v"] = round(float(kw["threshold_v"]), 1)
            if not -5 <= kw["threshold_v"] <= 5:
                raise ValueError("threshold must be within ±5 V")
        if "trigger" in kw:
            trig = {}
            for c, v in (kw["trigger"] or {}).items():
                c, v = int(c), str(v).upper()
                if not 0 <= c < D.NCH or v not in P.TRIGGER_CODES:
                    raise ValueError(f"bad trigger condition {c}: {v}")
                if v != "X":
                    trig[str(c)] = v
            kw["trigger"] = trig
        if "trigger_position" in kw:
            kw["trigger_position"] = min(1.0, max(0.0, float(kw["trigger_position"])))
        if "trigger_timeout" in kw:
            kw["trigger_timeout"] = min(3600.0, max(0.5, float(kw["trigger_timeout"])))
        if "channels" in kw:
            ch = sorted({int(c) for c in kw["channels"] or []})
            if any(not 0 <= c < D.NCH for c in ch):
                raise ValueError("channels must be 0 … 15")
            kw["channels"] = [] if len(ch) == D.NCH else ch
        new = {**cur, **kw}
        rate, nch = new["sample_rate"], len(new["channels"] or []) or D.NCH
        pre = bool(new["trigger"]) and new["trigger_position"] > 0          # needs the device buffer
        limit = P.max_depth(rate, nch, pre, new["rle"])
        if new["depth"] > limit:
            raise ValueError(f"capture too long: max {limit / 1e6:,.0f} M samples = {limit / rate:.4g} s at "
                             f"{rate / 1e6:g} MHz with {nch} channels{' and a pre-trigger' if pre else ''}"
                             + ("" if new["rle"] else " (RLE allows more for quiet signals)"))
        if rate in P.MAX_CHANNELS:
            if nch > P.MAX_CHANNELS[rate]:
                raise ValueError(f"{rate / 1e6:g} MHz needs ≤ {P.MAX_CHANNELS[rate]} recorded channels")
        return kw

    def _ensure(self) -> bool:
        if self.state == "ready":
            return True
        self._connect(False)
        return self.state == "ready"

    def _connect(self, allow_atk: bool):
        if self.dev:
            try:
                self.dev.close()
            except Exception:
                pass
            self.dev = None
        self._set("connecting", "booting analyzer…")
        try:
            dev = D.ATK(n_urbs=int(self.settings["urbs"]), verbose=False,
                        rearm=self.settings["rearm"], depth=int(self.settings["depth"]),
                        sample_rate=int(self.settings["sample_rate"]),
                        threshold_v=float(self.settings["threshold_v"]), device=self.srv.device)
            dev.open()
            dev.init(allow_atk=allow_atk)
            self.dev, self.identity = dev, dev.identity
            self._set("ready", "connected")
            self.srv.log(f"analyzer ready ({P.describe_device(dev.identity)}, USB {dev.location})")
        except Exception as e:
            self.dev = None
            self._set("error", str(e))
            self.srv.log(f"connect failed: {e}", "error")

    def _capture(self, continuous: bool):
        self.dev.cancel.clear()
        self.state = "capturing"
        t_cycle = time.monotonic()
        prev_start = self._last_start if continuous else None
        if continuous:
            self._last_start = t_cycle                # the interval counts from the start
        if self.settings["trigger"] or self.settings["depth"] / self.settings["sample_rate"] > 1.5:
            self._push_status()                       # long enough to show (and cancel)
        try:
            st = self.settings
            trig = {int(k): v for k, v in st["trigger"].items()} or None
            c = self.dev.capture(trigger=trig, trigger_position=st["trigger_position"],
                                 trigger_timeout=st["trigger_timeout"], channels=st["channels"] or None,
                                 rle=st["rle"])
        except D.ATKError as e:
            if "cancelled" in str(e):
                self.srv.log("capture cancelled", "info")
            elif self.settings["trigger"] and "incomplete capture: 0/" in str(e):
                self.srv.log(f"no trigger within {self.settings['trigger_timeout']:g} s", "info")
            else:
                self.stats["errors"] += 1
                self.srv.log(f"capture failed: {e}", "warn")
            self.state = "ready" if self.dev and self.dev.state == "idle" else "error"
            if self.state == "error":
                self.continuous = False
                self.message = str(e)
            self._push_status()
            return
        except Exception as e:  # USB gone etc.
            self.stats["errors"] += 1
            self.continuous = False
            self.dev = None
            self._set("error", f"USB error: {e}")
            self.srv.log(f"USB error: {e} — reconnect the analyzer", "error")
            return
        self.state = "ready"
        self._process(c, A.signals_from_capture(c), continuous, t_cycle, prev_start, st)

    def _roll(self):
        """Gap-free continuous run (roll mode): one stream, cut into chunks that are stored as
        captures with a 0 ms gap. Ends when the run stops or a command is queued (the run then
        restarts after it)."""
        st = self.settings
        rate, chans = int(st["sample_rate"]), st["channels"] or list(range(D.NCH))
        if st["trigger"] and not self._roll_warned:
            self.srv.log("gap-free run: the hardware trigger is not used", "info")
            self._roll_warned = True
        self.dev.cancel.clear()
        self.state = "capturing"
        self._push_status()
        t_wall = time.time()
        gen = self.dev.roll(sample_rate=rate, channels=chans, chunk_s=float(st["roll_chunk_s"]))
        try:
            for start, sigs in gen:
                c = types.SimpleNamespace(t_start=t_wall + start / rate, rate=rate, depth=sigs[0].n,
                                          channels=tuple(chans), truncated=False)
                t = time.monotonic()
                self.state = "ready"
                self._process(c, sigs, True, t, self._last_start, st)
                self.state = "capturing"
                self._last_start = t
                if not self.continuous or not self.q.empty():
                    break
        except D.ATKError as e:
            self.stats["errors"] += 1
            self.continuous = False
            self.srv.log(f"gap-free run failed: {e}", "warn")
        except Exception as e:  # USB gone etc.
            self.stats["errors"] += 1
            self.continuous = False
            self.dev = None
            self._set("error", f"USB error: {e}")
            return
        finally:
            gen.close()
        self.state = "ready" if self.dev and self.dev.state == "idle" else "error"
        self._push_status()

    def _process(self, c, sigs, continuous, t_cycle, prev_start, st):
        """Statistics, keep filter, store, recording and stop conditions for one capture."""
        if c.truncated:
            self.srv.log(f"device memory full: {sigs[0].n / c.rate:.3f} s of {c.depth / c.rate:g} s recorded", "warn")
        dur = sigs[0].n / c.rate
        gap = None if self.last_end is None else max(0.0, (c.t_start - self.last_end) * 1e3)
        self.last_end = c.t_start + dur
        self.seq += 1
        # cycle = start-to-start period of a continuous run (includes the interval and the
        # host work between captures); for the first capture / single captures: capture time
        cyc = (t_cycle - prev_start) if prev_start is not None else time.monotonic() - t_cycle
        if prev_start is not None or not (continuous and self.settings["interval_s"] > 0):
            self._cycle.append(cyc)       # the first capture of an interval run says nothing yet
        self.stats["captures"] += 1
        if self._cycle:
            avg = sum(self._cycle) / len(self._cycle)
            self.stats.update(cycle_s=round(avg, 3), coverage=round(min(1.0, dur / avg), 3))
        if continuous:
            self.stats["run_captures"] += 1

        # software trigger / keep filter
        chans = self.settings["keep_channels"] or list(range(D.NCH))
        seen = filter_signals(sigs, st["glitch"], c.rate)
        active = any(seen[int(ch)].nedges for ch in chans)
        if self.settings["keep"] == "uart":
            u = self.settings["keep_uart"]
            active = not u["data"] or bool(A.find_uart(seen[u["ch"]], c.rate, bytes.fromhex(u["data"]), u["baud"]))
        elif self.settings["keep"] == "decoded":       # software trigger on any decoder's output
            k = self.settings["keep_decoded"]
            if k["decoder"] and k["match"]:
                try:
                    ann = A.run_decoders(seen, c.rate, [dict(k["decoder"], name=k["decoder"].get("name") or "keep")])
                    active = bool(A.find_decoded(ann, k["match"]))
                except Exception as e:                  # a broken decoder config keeps everything
                    self.srv.log(f"decoded match failed: {e}", "error")
                    active = True
        if self.settings["keep"] != "all" and not active:
            self.stats["skipped"] += 1
            self.srv.publish({"type": "skipped", "seq": self.seq, "stats": self.stats})
        else:
            cap, dropped = self.srv.store.add(c.t_start, sigs, self.seq, gap,
                                              os.path.basename(self.recording) if self.recording else None,
                                              c.rate, list(c.channels), c.truncated)
            if self.recording:
                try:
                    save_capture(self.recording, cap)
                    self.rec_count += 1
                except Exception as e:
                    self.srv.log(f"recording write failed: {e}", "error")
            self.srv.publish({"type": "capture", "cap": cap.meta(), "dropped": dropped,
                              "stats": self.stats, "rec_count": self.rec_count})

        if continuous:
            n_lim = int(self.settings["stop_after"] or 0)
            if n_lim and self.stats["run_captures"] >= n_lim:
                self.continuous = False
                self.srv.log(f"stopped after {n_lim} captures")
            elif self.settings["stop_on_activity"] and active:
                self.continuous = False
                self.srv.log("software trigger: match — stopped")
        self._push_status()


# ---------------------------------------------------------------------------
# HTTP / WebSocket
# ---------------------------------------------------------------------------

class Server:
    def __init__(self):
        self.store = Store()
        self.clients: set[web.WebSocketResponse] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.logbuf = collections.deque(maxlen=300)
        self.device: str | None = os.environ.get("ATK_DEVICE") or None   # USB location, None = first
        self.worker = Worker(self)
        D.log = lambda m: self.log(m)  # route driver messages (ATK init) into the UI log

    # -- events ----------------------------------------------------------------
    def publish(self, msg: dict):
        if not self.loop:
            return
        data = json.dumps(msg)

        async def send():
            for ws in list(self.clients):
                try:
                    await ws.send_str(data)
                except Exception:
                    self.clients.discard(ws)
        asyncio.run_coroutine_threadsafe(send(), self.loop)

    def log(self, text: str, level: str = "info"):
        e = {"t": time.time(), "level": level, "text": text}
        self.logbuf.append(e)
        print(f"[{level}] {text}", flush=True)
        self.publish({"type": "log", **e})

    async def run_blocking(self, fn, *a):
        return await asyncio.get_running_loop().run_in_executor(None, fn, *a)

    # -- routes ----------------------------------------------------------------
    def routes(self, app: web.Application):
        r = app.router
        r.add_get("/", self.index)
        r.add_static("/static/", WEB_DIR, show_index=False)
        r.add_get("/ws", self.ws)
        r.add_get("/api/status", self.h_status)
        for name in ("connect", "disconnect", "capture", "start", "stop"):
            r.add_post(f"/api/{name}", self._cmd(name))
        r.add_post("/api/cancel", self.h_cancel)
        r.add_post("/api/settings", self.h_settings)
        r.add_post("/api/record", self.h_record)
        r.add_post("/api/pwm", self.h_pwm)
        r.add_get("/api/captures", self.h_list)
        r.add_delete("/api/captures", self.h_clear)
        r.add_get(r"/api/captures/{id:\d+}/wave", self.h_wave)
        r.add_get(r"/api/captures/{id:\d+}/measure", self.h_measure)
        r.add_post(r"/api/captures/{id:\d+}/decode", self.h_decode)
        r.add_post(r"/api/captures/{id:\d+}/autodetect", self.h_autodetect)
        r.add_get(r"/api/captures/{id:\d+}/stats", self.h_stats)
        r.add_get(r"/api/captures/{id:\d+}/edges", self.h_edges)
        r.add_get(r"/api/captures/{id:\d+}/find", self.h_find)
        r.add_post("/api/export", self.h_export)
        r.add_post("/api/import", self.h_import)
        r.add_post(r"/api/captures/{id:\d+}/copy_channel", self.h_copy_channel)
        r.add_get("/api/sigrok/decoders", self.h_sigrok)
        r.add_post("/api/sigrok/reload", self.h_sigrok)
        r.add_get("/api/sigrok/source", self.h_sigrok_source)
        r.add_get("/api/recordings", self.h_recordings)
        r.add_post("/api/recordings/load", self.h_rec_load)

    async def index(self, req):
        return web.FileResponse(os.path.join(WEB_DIR, "index.html"),
                                headers={"Cache-Control": "no-cache"})

    async def ws(self, req):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(req)
        self.clients.add(ws)
        await ws.send_json({"type": "hello", "status": self.worker.status(),
                            "captures": [c.meta() for c in self.store.all()],
                            "log": list(self.logbuf)})
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.clients.discard(ws)
        return ws

    async def h_status(self, req):
        return web.json_response(self.worker.status())

    def _cmd(self, name):
        async def h(req):
            kw = {}
            if req.can_read_body:
                try:
                    kw = await req.json()
                except Exception:
                    kw = {}
            self.worker.post(name, **(kw or {}))
            return web.json_response({"ok": True})
        return h

    async def h_settings(self, req):
        body = await req.json()
        try:
            self.worker._validate(body, self.worker.settings)
        except (ValueError, TypeError, KeyError) as e:
            raise web.HTTPBadRequest(text=str(e))
        self.worker.post("settings", **body)
        return web.json_response({"ok": True})

    async def h_cancel(self, req):
        """Abort the capture in progress (and a continuous run). Not queued: the worker is busy."""
        dev = self.worker.dev
        self.worker.continuous = False
        if dev and self.worker.state == "capturing":
            dev.cancel.set()
        return web.json_response({"ok": True})

    async def h_pwm(self, req):
        self.worker.post("pwm", **(await req.json()))
        return web.json_response({"ok": True})

    async def h_record(self, req):
        self.worker.post("record", **(await req.json()))
        return web.json_response({"ok": True})

    async def h_list(self, req):
        return web.json_response([c.meta() for c in self.store.all()])

    async def h_clear(self, req):
        self.store.clear()
        self.publish({"type": "cleared"})
        return web.json_response({"ok": True})

    async def h_wave(self, req):
        cap = self.store.get(int(req.match_info["id"]))
        q = req.query
        n = cap.signals[0].n
        start = int(float(q.get("start", 0)))
        end = int(float(q.get("end", n)))
        px = max(16, min(8000, int(q.get("px", 1500))))
        chans = [int(x) for x in q.get("ch", ",".join(map(str, range(D.NCH)))).split(",") if x != ""]

        def work():
            return {"id": cap.id, "start": start, "end": end, "px": px,
                    "ch": {c: cap.signals[c].wave(start, end, px) for c in chans}}
        return web.json_response(await self.run_blocking(work))

    async def h_measure(self, req):
        cap = self.store.get(int(req.match_info["id"]))
        ch, t = int(req.query["ch"]), int(float(req.query["t"]))
        return web.json_response(cap.signals[ch].measure(t))

    async def h_stats(self, req):
        cap = self.store.get(int(req.match_info["id"]))
        chans = [int(x) for x in req.query.get("ch", ",".join(map(str, range(D.NCH)))).split(",") if x != ""]
        def work():
            return {"id": cap.id, "seq": cap.seq, "t": cap.t, "rate": cap.rate, "samples": cap.signals[0].n,
                    "channels": {c: cap.signals[c].stats(cap.rate) for c in chans}}
        return web.json_response(await self.run_blocking(work))

    async def h_edges(self, req):
        cap = self.store.get(int(req.match_info["id"]))
        q = req.query
        s = cap.signals[int(q["ch"])]
        start = int(float(q.get("start", 0)))
        end = int(float(q.get("end", s.n)))
        limit = max(1, min(100_000, int(q.get("limit", 2000))))
        return web.json_response({"id": cap.id, "rate": cap.rate, **s.edges_between(start, end, limit)})

    async def h_find(self, req):
        """Waveform search: ?cond={"1":"F","0":"1"}&start=&end=&limit="""
        cap = self.store.get(int(req.match_info["id"]))
        q = req.query
        try:
            cond = {int(c): v for c, v in json.loads(q["cond"]).items()}
            start = max(0, int(float(q.get("start", 0))))
            end = min(cap.signals[0].n, int(float(q.get("end", cap.signals[0].n))))
            limit = max(1, min(100_000, int(q.get("limit", 5000))))
            hits = await self.run_blocking(A.find_waveform, cap.signals, cond, start, end)
        except (ValueError, KeyError, AttributeError, TypeError) as e:
            raise web.HTTPBadRequest(text=f"bad search: {e}")
        return web.json_response({"id": cap.id, "rate": cap.rate, "total": int(len(hits)),
                                  "hits": hits[:limit].tolist()})

    async def h_decode(self, req):
        cap = self.store.get(int(req.match_info["id"]))
        body = await req.json()
        win = body.get("window")
        win = (int(win[0]), int(win[1])) if win else None
        ann = await self.run_blocking(self.store.decode, cap, body.get("decoders", []), win)
        return web.json_response({"id": cap.id, "ann": ann, "window": list(win) if win else None})

    async def h_autodetect(self, req):
        """Protocol auto-detection: {channels?: [0-based], start?, end?, buses?: true} → the
        atk.autodetect.detect() result. Default channels: every channel with edges."""
        cap = self.store.get(int(req.match_info["id"]))
        b = (await req.json()) if req.can_read_body else {}
        try:
            n = min(s.n for s in cap.signals)
            chans = b.get("channels")
            if chans is None:
                chans = [c for c, s in enumerate(cap.signals) if s.nedges]
            chans = sorted({int(c) for c in chans})
            if any(not 0 <= c < D.NCH for c in chans):
                raise ValueError(f"channels must be 0 … {D.NCH - 1}")
            start = max(0, int(float(b.get("start") or 0)))
            end = b.get("end")
            end = None if end in (None, "") or int(float(end)) >= n else int(float(end))
            if end is not None and end <= start:
                raise ValueError("end must be after start")
            buses = bool(b.get("buses", True))
        except (ValueError, TypeError, AttributeError) as e:
            raise web.HTTPBadRequest(text=f"bad request: {e}")
        if not chans:
            return web.json_response({"channels": {}, "buses": [], "best": [], "idle": [], "ms": 0.0,
                                      "analysed": []})
        r = await self.run_blocking(self.store.autodetect, cap, chans, start, end, buses)
        return web.json_response({**r, "id": cap.id, "analysed": chans})

    async def h_export(self, req):
        b = await req.json()
        fmt = b.get("fmt", "sr")
        names = b.get("names") or DEFAULT_NAMES
        ids = b.get("ids", "all")
        caps = self.store.all() if ids == "all" else [self.store.get(int(i)) for i in ids]
        if not caps:
            raise web.HTTPBadRequest(text="no captures")
        stamp = datetime.fromtimestamp(caps[0].t).strftime("%Y%m%d-%H%M%S")
        rate = caps[0].rate
        if fmt not in ("sr", "vcd", "csv", "bin", "atkdl", "samples"):
            raise web.HTTPBadRequest(text=f"unknown export format {fmt!r} (sr, vcd, csv, bin, atkdl, samples)")
        if fmt == "atkdl" and len(caps) != 1:
            raise web.HTTPBadRequest(text=".atkdl holds one capture — export the current capture")
        if fmt in ("sr", "vcd", "bin", "samples") and any(c.rate != rate for c in caps):
            raise web.HTTPBadRequest(text="captures use different sample rates — export them separately")

        if fmt in ("sr", "bin") and sum(c.signals[0].n for c in caps) > MAX_SR_SAMPLES:
            raise web.HTTPBadRequest(text=f"too many samples for .{fmt} (it stores every sample, max "
                                          f"{MAX_SR_SAMPLES / 1e6:,.0f} M) — export fewer captures or VCD instead")

        def work():
            if fmt == "sr":
                return A.export_sr(caps, names, rate), "application/zip", "sr"
            if fmt == "vcd":
                return A.export_vcd(caps, names, rate), "text/plain", "vcd"
            if fmt == "bin":
                return A.export_bin(caps, rate), "application/octet-stream", "bin"
            if fmt == "samples":
                return A.export_samples_csv(caps, names, rate), "text/csv", "csv"
            if fmt == "atkdl":
                buf = io.BytesIO()
                c = caps[0]
                K.write_atkdl(buf, c.signals, c.rate, c.enabled, [n if n else "" for n in names], t=c.t)
                return buf.getvalue(), "application/zip", "atkdl"
            if fmt == "csv":
                rows = []
                for c in caps:
                    for a in self.store.decode(c, b.get("decoders", [])):
                        rows.append((c.id, c.t + a["s"] / c.rate, a["s"], a["s"] / c.rate,
                                     a["row"], a["text"], a.get("val"), a["kind"]))
                return A.export_csv(rows), "text/csv", "csv"
            raise ValueError(fmt)
        try:
            data, ctype, ext = await self.run_blocking(work)
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e))
        fname = f"atk_{stamp}_{len(caps)}cap.{ext}"
        if fmt == "bin":     # no room for metadata in the file: rate in the name, 16 channels × uint16 LE
            r = f"{rate / 1e9:g}GHz" if rate >= 1e9 else f"{rate / 1e6:g}MHz" if rate >= 1e6 else f"{rate / 1e3:g}kHz"
            fname = f"atk_{stamp}_{len(caps)}cap_{r}_u16le.bin"
        return web.Response(body=data, content_type=ctype,
                            headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    async def h_copy_channel(self, req):
        """Copy a channel of another capture into this one: {from_capture, from_ch, to_ch,
        align: "start" | "trigger" (needs from_trigger/to_trigger samples)}. Same sample rate."""
        dst = self.store.get(int(req.match_info["id"]))
        b = await req.json()
        try:
            src = self.store.get(int(b["from_capture"]))
            fc, tc = int(b["from_ch"]), int(b["to_ch"])
            if src.rate != dst.rate:
                raise ValueError(f"sample rates differ ({src.rate / 1e6:g} vs {dst.rate / 1e6:g} MHz)")
            if not (0 <= fc < D.NCH and 0 <= tc < D.NCH):
                raise ValueError("channels must be 0 … 15")
            shift = int(b.get("to_trigger", 0)) - int(b.get("from_trigger", 0)) if b.get("align") == "trigger" else 0
        except (KeyError, ValueError, TypeError) as e:
            raise web.HTTPBadRequest(text=f"bad request: {e}")
        n = dst.raw[0].n
        with self.store.lock:
            dst.raw[tc] = A.copy_channel(src.raw[fc], n, shift)
            if tc not in dst.enabled:
                dst.enabled = sorted(dst.enabled + [tc])
            dst.set_glitch(self.store.glitch)
        self.store.forget(dst.id)
        self.log(f"capture {dst.id}: CH{tc + 1:02d} ← capture {src.id} CH{fc + 1:02d}")
        self.publish({"type": "reload", "keep": True, "captures": [c.meta() for c in self.store.all()]})
        return web.json_response({"ok": True, "edges": dst.raw[tc].nedges})

    async def h_sigrok(self, req):
        """Installed protocol decoders (id, name, kind base/upper, chain, channels, options,
        origin) for the decoder editor; POST /api/sigrok/reload rereads the folders."""
        from atk import sigrok
        reload = req.method == "POST"
        if not sigrok.available():
            return web.json_response({"available": False, "decoders": [], "custom_dir": sigrok.CUSTOM_DIR})
        dec = await self.run_blocking(sigrok.reload if reload else sigrok.list_decoders)
        if reload:
            self.store.forget(None)
            decode_pool(reset=True)                     # the worker processes reload too
        return web.json_response({"available": True, "decoders": dec, "custom_dir": sigrok.CUSTOM_DIR,
                                  "folders": [{"path": d, "origin": sigrok._origin(d)} for d in sigrok._dirs()],
                                  "broken": dict(sigrok._BROKEN)})

    async def h_sigrok_source(self, req):
        """Read-only: the Python files of one decoder (for the MCP tools that write custom ones)."""
        from atk import sigrok
        try:
            return web.json_response(await self.run_blocking(sigrok.source, req.query.get("id", "")))
        except (ModuleNotFoundError, OSError) as e:
            raise web.HTTPNotFound(text=str(e))

    async def h_import(self, req):
        """Open an ATK-Logic session file (.atkdl, request body) as a new capture."""
        name = os.path.basename(req.query.get("name", "import.atkdl"))
        body = await req.read()
        try:
            f = await self.run_blocking(K.read_atkdl, body)
        except (ValueError, KeyError, OSError, __import__("zipfile").BadZipFile) as e:
            raise web.HTTPBadRequest(text=f"not a readable .atkdl file: {e}")
        cap, dropped = self.store.add(f.t or time.time(), f.signals, self.store.next_id, None, name, f.rate, f.enabled)
        cap.trigger = f.trigger_sample
        self.log(f"imported {name}: {f.signals[0].n / f.rate:g} s at {f.rate / 1e6:g} MHz")
        self.publish({"type": "capture", "cap": cap.meta(), "dropped": dropped,
                      "stats": self.worker.stats, "rec_count": self.worker.rec_count})
        return web.json_response({"ok": True, "id": cap.id, "rate": f.rate, "samples": f.signals[0].n,
                                  "enabled": f.enabled, "names": f.names, "trigger": f.trigger_sample,
                                  "decoders": f.our_decoders()})

    async def h_recordings(self, req):
        return web.json_response(await self.run_blocking(list_recordings))

    async def h_rec_load(self, req):
        name = os.path.basename((await req.json())["name"])
        path = os.path.join(REC_DIR, name)
        if not os.path.isdir(path):
            raise web.HTTPNotFound(text=name)

        def work():
            files = sorted(glob.glob(os.path.join(path, "cap_*.npz")))
            self.store.clear()
            self.store.max_caps = max(self.store.max_caps, len(files))
            prev_end = None
            for f in files:
                t, sigs = load_capture_file(f)
                rate = load_capture_rate(f)
                enabled = load_capture_enabled(f)
                seq = int(os.path.basename(f)[4:10])
                gap = None if prev_end is None else max(0.0, (t - prev_end) * 1e3)
                prev_end = t + sigs[0].n / rate
                self.store.add(t, sigs, seq, gap, name, rate, enabled, load_capture_truncated(f))
            return len(files)
        n = await self.run_blocking(work)
        self.log(f"loaded recording {name} ({n} captures)")
        self.publish({"type": "reload", "captures": [c.meta() for c in self.store.all()]})
        return web.json_response({"ok": True, "captures": n})


def main():
    from atk.paths import utf8_console
    utf8_console()
    ap = argparse.ArgumentParser(description="ATK logic analyzer web app")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--no-connect", action="store_true", help="don't connect on startup")
    ap.add_argument("--open", action="store_true", help="open the UI in a browser")
    ap.add_argument("--device", help="USB location of the analyzer when several are plugged in "
                                     "(e.g. 3-2; --list-devices shows them; default: the first)")
    ap.add_argument("--list-devices", action="store_true", help="list connected analyzers and exit")
    args = ap.parse_args()
    if args.list_devices:
        devs = D.list_devices()
        print("\n".join(f"{d['location']}  (bus {d['bus']}, address {d['address']})" for d in devs)
              or "no analyzer found")
        return

    srv = Server()
    if args.device:
        srv.device = args.device
    app = web.Application(client_max_size=1024 * 1024 * 1024)
    srv.routes(app)

    async def on_start(app):
        srv.loop = asyncio.get_running_loop()
        srv.worker.start()
        if not args.no_connect:
            srv.worker.post("connect")
        url = f"http://{args.host}:{args.port}"
        print(f"\n  ATK web app → {url}\n", flush=True)
        if args.open:
            webbrowser.open(url)

    async def on_stop(app):
        srv.worker.shutdown()
        if _POOL is not None:
            _POOL.shutdown(wait=False, cancel_futures=True)
        for ws in list(srv.clients):
            await ws.close()

    app.on_startup.append(on_start)
    app.on_shutdown.append(on_stop)
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
