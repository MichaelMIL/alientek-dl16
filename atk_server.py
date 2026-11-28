"""
atk_server.py — web app backend for the ATK DL16 Plus logic analyzer.

    source myenv/bin/activate
    python3 atk_server.py [--port 8080] [--host 127.0.0.1] [--no-connect] [--open]

then browse to http://127.0.0.1:8080

One worker thread owns the USB device (single / continuous capture, disk recording).
The asyncio side serves the UI, a JSON API and a WebSocket that pushes status,
new-capture and log events. Captures are kept as edge lists (atk_analysis.Signal), so
hundreds of 500 ms captures fit easily in memory.
"""
from __future__ import annotations

import argparse, asyncio, collections, glob, json, os, queue, threading, time, traceback
import webbrowser
from datetime import datetime

import numpy as np
from aiohttp import web, WSMsgType

import atk_driver as D
import atk_analysis as A

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, "web")
REC_DIR = os.path.join(HERE, "recordings")
RATE = D.SAMPLE_RATE
DEFAULT_NAMES = [f"CH{c + 1:02d}" for c in range(D.NCH)]


# ---------------------------------------------------------------------------
# Capture store
# ---------------------------------------------------------------------------

class Cap:
    __slots__ = ("id", "t", "signals", "seq", "gap_ms", "session")

    def __init__(self, id, t, signals, seq, gap_ms=None, session=None):
        self.id, self.t, self.signals, self.seq = id, t, signals, seq
        self.gap_ms, self.session = gap_ms, session

    def meta(self) -> dict:
        return {"id": self.id, "t": self.t, "seq": self.seq, "n": self.signals[0].n,
                "dur": self.signals[0].n / RATE, "gap_ms": self.gap_ms,
                "edges": [s.nedges for s in self.signals],
                "l0": [s.l0 for s in self.signals],
                "high": [round(s.high_fraction(), 4) if s.nedges else s.l0 for s in self.signals],
                "session": self.session}


class Store:
    def __init__(self, max_caps=200):
        self.lock = threading.Lock()
        self.caps: "collections.OrderedDict[int, Cap]" = collections.OrderedDict()
        self.next_id = 1
        self.max_caps = max_caps
        self.decode_cache: "collections.OrderedDict[tuple, list]" = collections.OrderedDict()

    def add(self, t, signals, seq, gap_ms=None, session=None) -> tuple[Cap, list[int]]:
        with self.lock:
            cap = Cap(self.next_id, t, signals, seq, gap_ms, session)
            self.next_id += 1
            self.caps[cap.id] = cap
            dropped = []
            while len(self.caps) > self.max_caps:
                dropped.append(self.caps.popitem(last=False)[0])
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

    def decode(self, cap: Cap, decoders: list[dict]) -> list[dict]:
        key = (cap.id, json.dumps(decoders, sort_keys=True))
        with self.lock:
            if key in self.decode_cache:
                self.decode_cache.move_to_end(key)
                return self.decode_cache[key]
        ann = A.run_decoders(cap.signals, RATE, decoders)
        with self.lock:
            self.decode_cache[key] = ann
            while len(self.decode_cache) > 256:
                self.decode_cache.popitem(last=False)
        return ann


# ---------------------------------------------------------------------------
# Disk recording (one .npz per capture, edge lists)
# ---------------------------------------------------------------------------

def save_capture(dirpath: str, cap: Cap):
    arrs = {f"e{c}": s.e for c, s in enumerate(cap.signals)}
    np.savez_compressed(os.path.join(dirpath, f"cap_{cap.seq:06d}.npz"),
                        l0=np.array([s.l0 for s in cap.signals], np.uint8),
                        n=np.array([s.n for s in cap.signals], np.int64),
                        t=np.array([cap.t]), **arrs)


def load_capture_file(path: str):
    z = np.load(path)
    sigs = [A.Signal(int(z["l0"][c]), z[f"e{c}"], int(z["n"][c])) for c in range(len(z["l0"]))]
    return float(z["t"][0]), sigs


def list_recordings() -> list[dict]:
    out = []
    for d in sorted(glob.glob(os.path.join(REC_DIR, "*")), reverse=True):
        if not os.path.isdir(d):
            continue
        files = glob.glob(os.path.join(d, "cap_*.npz"))
        size = sum(os.path.getsize(f) for f in files)
        info = {}
        try:
            info = json.load(open(os.path.join(d, "session.json")))
        except Exception:
            pass
        out.append({"name": os.path.basename(d), "captures": len(files), "bytes": size, **info})
    return out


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
                         "stop_after": 0, "stop_on_activity": False, "max_captures": 200,
                         "urbs": 32}
        self.stats = {"captures": 0, "skipped": 0, "errors": 0, "cycle_s": None,
                      "coverage": None, "run_start": None, "run_captures": 0}
        self._stop = threading.Event()
        self._cycle = collections.deque(maxlen=10)

    # -- api -----------------------------------------------------------------
    def post(self, cmd: str, **kw):
        self.q.put((cmd, kw))

    def status(self) -> dict:
        return {"state": self.state, "message": self.message, "identity": self.identity,
                "continuous": self.continuous, "recording": self.recording,
                "rec_count": self.rec_count, "settings": self.settings, "stats": self.stats,
                "rate": RATE, "depth": D.DEPTH}

    def _push_status(self):
        self.srv.publish({"type": "status", **self.status()})

    def _set(self, state, message=""):
        self.state, self.message = state, message
        self._push_status()

    # -- thread ----------------------------------------------------------------
    def run(self):
        while not self._stop.is_set():
            try:
                cmd, kw = (self.q.get_nowait() if self.continuous and self.state == "ready"
                           else self.q.get(timeout=0.25))
            except queue.Empty:
                cmd = None
            try:
                if cmd:
                    self._handle(cmd, kw)
                elif self.continuous and self.state == "ready":
                    self._capture(continuous=True)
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
            self._connect(kw.get("allow_atk", True))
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
                self.srv.log("continuous capture started")
                self._push_status()
        elif cmd == "stop":
            if self.continuous:
                self.continuous = False
                self.srv.log("continuous capture stopped")
            self._push_status()
        elif cmd == "settings":
            for k, v in kw.items():
                if k in self.settings:
                    self.settings[k] = v
            self.srv.store.max_caps = int(self.settings["max_captures"])
            if self.dev:
                self.dev.rearm = self.settings["rearm"]
            self._push_status()
        elif cmd == "record":
            if kw.get("on"):
                name = datetime.now().strftime("%Y%m%d-%H%M%S")
                path = os.path.join(REC_DIR, name)
                os.makedirs(path, exist_ok=True)
                json.dump({"started": time.time(), "rate": RATE, "depth": D.DEPTH,
                           "names": kw.get("names") or DEFAULT_NAMES},
                          open(os.path.join(path, "session.json"), "w"))
                self.recording, self.rec_count = path, 0
                self.srv.log(f"recording to {path}")
            else:
                if self.recording:
                    self.srv.log(f"recording stopped ({self.rec_count} captures saved)")
                self.recording = None
            self._push_status()

    def _ensure(self) -> bool:
        if self.state == "ready":
            return True
        self._connect(True)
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
                        rearm=self.settings["rearm"])
            dev.open()
            dev.init(allow_atk=allow_atk)
            self.dev, self.identity = dev, dev.identity
            self._set("ready", "connected")
            self.srv.log(f"analyzer ready (rev {dev.identity['revision']}, "
                         f"fw {dev.identity['fw_major']}.{dev.identity['fw_minor']})")
        except Exception as e:
            self.dev = None
            self._set("error", str(e))
            self.srv.log(f"connect failed: {e}", "error")

    def _capture(self, continuous: bool):
        self.state = "capturing"
        t_cycle = time.monotonic()
        try:
            c = self.dev.capture()
        except D.ATKError as e:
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

        sigs = A.signals_from_packed(c.packed)
        dur = sigs[0].n / RATE
        gap = None if self.last_end is None else max(0.0, (c.t_start - self.last_end) * 1e3)
        self.last_end = c.t_start + dur
        self.seq += 1
        cyc = time.monotonic() - t_cycle
        self._cycle.append(cyc)
        avg = sum(self._cycle) / len(self._cycle)
        self.stats.update(captures=self.stats["captures"] + 1, cycle_s=round(avg, 3),
                          coverage=round(min(1.0, dur / avg), 3))
        if continuous:
            self.stats["run_captures"] += 1

        # software trigger / keep filter
        chans = self.settings["keep_channels"] or list(range(D.NCH))
        active = any(sigs[int(ch)].nedges for ch in chans)
        if self.settings["keep"] == "activity" and not active:
            self.stats["skipped"] += 1
            self.srv.publish({"type": "skipped", "seq": self.seq, "stats": self.stats})
        else:
            cap, dropped = self.srv.store.add(c.t_start, sigs, self.seq, gap,
                                              os.path.basename(self.recording) if self.recording else None)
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
                self.srv.log("trigger: activity detected — stopped")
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
        r.add_post("/api/settings", self.h_settings)
        r.add_post("/api/record", self.h_record)
        r.add_get("/api/captures", self.h_list)
        r.add_delete("/api/captures", self.h_clear)
        r.add_get(r"/api/captures/{id:\d+}/wave", self.h_wave)
        r.add_get(r"/api/captures/{id:\d+}/measure", self.h_measure)
        r.add_post(r"/api/captures/{id:\d+}/decode", self.h_decode)
        r.add_get(r"/api/captures/{id:\d+}/stats", self.h_stats)
        r.add_get(r"/api/captures/{id:\d+}/edges", self.h_edges)
        r.add_post("/api/export", self.h_export)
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
        self.worker.post("settings", **(await req.json()))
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
            return {"id": cap.id, "seq": cap.seq, "t": cap.t, "rate": RATE, "samples": cap.signals[0].n,
                    "channels": {c: cap.signals[c].stats(RATE) for c in chans}}
        return web.json_response(await self.run_blocking(work))

    async def h_edges(self, req):
        cap = self.store.get(int(req.match_info["id"]))
        q = req.query
        s = cap.signals[int(q["ch"])]
        start = int(float(q.get("start", 0)))
        end = int(float(q.get("end", s.n)))
        limit = max(1, min(100_000, int(q.get("limit", 2000))))
        return web.json_response({"id": cap.id, "rate": RATE, **s.edges_between(start, end, limit)})

    async def h_decode(self, req):
        cap = self.store.get(int(req.match_info["id"]))
        body = await req.json()
        ann = await self.run_blocking(self.store.decode, cap, body.get("decoders", []))
        return web.json_response({"id": cap.id, "ann": ann})

    async def h_export(self, req):
        b = await req.json()
        fmt = b.get("fmt", "sr")
        names = b.get("names") or DEFAULT_NAMES
        ids = b.get("ids", "all")
        caps = self.store.all() if ids == "all" else [self.store.get(int(i)) for i in ids]
        if not caps:
            raise web.HTTPBadRequest(text="no captures")
        stamp = datetime.fromtimestamp(caps[0].t).strftime("%Y%m%d-%H%M%S")

        def work():
            if fmt == "sr":
                return A.export_sr(caps, names, RATE), "application/zip", "sr"
            if fmt == "vcd":
                return A.export_vcd(caps, names, RATE), "text/plain", "vcd"
            if fmt == "csv":
                rows = []
                for c in caps:
                    for a in self.store.decode(c, b.get("decoders", [])):
                        rows.append((c.id, c.t + a["s"] / RATE, a["s"], a["s"] / RATE,
                                     a["row"], a["text"], a.get("val"), a["kind"]))
                return A.export_csv(rows), "text/csv", "csv"
            raise ValueError(fmt)
        data, ctype, ext = await self.run_blocking(work)
        fname = f"atk_{stamp}_{len(caps)}cap.{ext}"
        return web.Response(body=data, content_type=ctype,
                            headers={"Content-Disposition": f'attachment; filename="{fname}"'})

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
                seq = int(os.path.basename(f)[4:10])
                gap = None if prev_end is None else max(0.0, (t - prev_end) * 1e3)
                prev_end = t + sigs[0].n / RATE
                self.store.add(t, sigs, seq, gap, name)
            return len(files)
        n = await self.run_blocking(work)
        self.log(f"loaded recording {name} ({n} captures)")
        self.publish({"type": "reload", "captures": [c.meta() for c in self.store.all()]})
        return web.json_response({"ok": True, "captures": n})


def main():
    ap = argparse.ArgumentParser(description="ATK logic analyzer web app")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--no-connect", action="store_true", help="don't connect on startup")
    ap.add_argument("--open", action="store_true", help="open the UI in a browser")
    args = ap.parse_args()

    srv = Server()
    app = web.Application(client_max_size=16 * 1024 * 1024)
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
        for ws in list(srv.clients):
            await ws.close()

    app.on_startup.append(on_start)
    app.on_shutdown.append(on_stop)
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
