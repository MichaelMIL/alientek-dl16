"""
Tests for the raw binary export (analysis.export_bin, POST /api/export fmt "bin") and the
continuous-capture interval (settings "interval_s", webapp Worker scheduling).

No analyzer needed: the Worker runs against a fake device, the HTTP part starts its own
backend with --no-connect on port 8098 and only loads the reference recording.

    python3 tests/test_interval_export.py          # or: python3 -m pytest tests/
"""
import glob, json, os, subprocess, sys, threading, time, types, urllib.request, urllib.error

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from atk import analysis as A
from atk import driver as D
from atk.recordings import load_capture_file, load_capture_rate
from webapp import server as W

REF = "20261128-175432"
REF_DIR = os.path.join(ROOT, "data", "recordings", REF)
PORT = 8098


# ---------------------------------------------------------------------------
# export_bin
# ---------------------------------------------------------------------------

def per_sample(sig: A.Signal, n: int) -> np.ndarray:
    """Independent reference: walk the samples one by one, toggling at each edge."""
    edges, out, lv = set(sig.e.tolist()), np.zeros(n, np.uint8), sig.l0
    for i in range(n):
        if i in edges:
            lv ^= 1
        out[i] = lv
    return out


def random_signal(rng, n, nedges, l0=None, extra=0):
    e = np.unique(rng.integers(0, n + extra, nedges)).astype(np.int32)    # extra: edges past n
    return A.Signal(int(rng.integers(0, 2)) if l0 is None else l0, e, n + extra)


def test_export_bin_synthetic():
    rng = np.random.default_rng(1)
    caps = []
    for n in (1, 7, 1000, 4099):
        sigs = [random_signal(rng, n, int(rng.integers(0, n + 3)), extra=int(rng.integers(0, 5)))
                for _ in range(D.NCH)]
        sigs[3] = A.Signal(1, np.zeros(0, np.int32), n + 2)           # constant high, no edges
        sigs[4] = A.Signal(0, np.array([0], np.int32), n)              # edge at sample 0
        sigs[15] = A.Signal(1, np.array([0, n - 1] if n > 1 else [0], np.int32), n)
        caps.append(types.SimpleNamespace(signals=sigs, rate=1e6))
    want = []
    for cap in caps:
        n = min(s.n for s in cap.signals)
        s16 = np.zeros(n, np.uint16)
        for c, s in enumerate(cap.signals):
            s16 |= per_sample(s, n).astype(np.uint16) << c
        want.append(s16)
    want = np.concatenate(want).astype("<u2").tobytes()
    for chunk in (1, 3, 64, 1000, 1 << 22):             # chunk boundaries everywhere
        got = A.export_bin(caps, 1e6, chunk=chunk)
        assert bytes(got) == want, f"chunk {chunk}"
    try:
        A.export_bin(caps, 2e6)
        raise AssertionError("rate mismatch not detected")
    except ValueError:
        pass
    assert len(A.export_bin([], 1e6)) == 0


def ref_caps():
    caps = []
    for f in sorted(glob.glob(os.path.join(REF_DIR, "cap_*.npz"))):
        t, sigs = load_capture_file(f)
        caps.append(types.SimpleNamespace(t=t, signals=sigs, rate=load_capture_rate(f)))
    assert len(caps) == 20, len(caps)
    return caps


def test_export_bin_reference_recording():
    caps = ref_caps()
    rate = caps[0].rate
    data = A.export_bin(caps, rate)
    lens = [min(s.n for s in c.signals) for c in caps]
    assert len(data) == 2 * sum(lens), (len(data), sum(lens))
    s16 = np.frombuffer(data, "<u2")
    rng = np.random.default_rng(2)
    off = 0
    for cap, n in zip(caps, lens):
        part = s16[off:off + n]
        # full comparison with the sigrok layout built from Signal.to_bits (as export_sr does)
        want = np.zeros(n, "<u2")
        for c, s in enumerate(cap.signals):
            want |= s.to_bits()[:n].astype("<u2") << c
        assert np.array_equal(part, want)
        # spot checks with Signal.level_at (searchsorted, no expansion), incl. every edge
        idx = np.unique(np.concatenate([rng.integers(0, n, 2000)] +
                                       [s.e[s.e < n] for s in cap.signals] +
                                       [np.maximum(s.e[s.e < n] - 1, 0) for s in cap.signals]))
        for c, s in enumerate(cap.signals):
            assert np.array_equal((part[idx] >> c) & 1, s.level_at(idx)), c
        off += n
    # UART "hello world" on channel index 1 (idle high) → bit 1 toggles
    b1 = (s16 >> 1) & 1
    assert b1.min() == 0 and b1.max() == 1
    # identical to the concatenated logic-1-* members of the .sr export (first 3 captures)
    import io, zipfile
    sr = zipfile.ZipFile(io.BytesIO(A.export_sr(caps[:3], [f"CH{i}" for i in range(16)], rate)))
    cat = b"".join(sr.read(f"logic-1-{k}") for k in (1, 2, 3))
    assert cat == bytes(A.export_bin(caps[:3], rate))


# ---------------------------------------------------------------------------
# interval scheduling (Worker with a fake device)
# ---------------------------------------------------------------------------

def test_next_capture_delay():
    f = W.next_capture_delay
    assert f(None, 5, 100) == 0
    assert f(100, 0, 100) == 0
    assert abs(f(100, 5, 101) - 4) < 1e-9
    assert f(100, 5, 106) == 0                      # capture took longer: start immediately


def test_validate_interval():
    cur = W.Worker(FakeSrv()).settings
    assert W.Worker._validate({"interval_s": "2.5"}, cur)["interval_s"] == 2.5
    assert W.Worker._validate({"interval_s": None}, cur)["interval_s"] == 0
    for bad in (-1, 86401, float("nan"), "x"):
        try:
            W.Worker._validate({"interval_s": bad}, cur)
            raise AssertionError(f"accepted {bad!r}")
        except ValueError:
            pass


class FakeSrv:
    def __init__(self):
        self.store = W.Store()
        self.logs, self.msgs = [], []

    def log(self, text, level="info"):
        self.logs.append((level, text))

    def publish(self, msg):
        self.msgs.append(json.loads(json.dumps(msg)))


class FakeDev:
    """Stands in for atk.driver.ATK: capture() takes `dur` seconds and returns an empty capture."""
    def __init__(self, dur):
        self.dur, self.starts = dur, []
        self.cancel = threading.Event()
        self.state = "idle"

    def capture(self, **kw):
        self.starts.append(time.monotonic())
        time.sleep(self.dur)
        return D.Capture(raw=b"", t_start=time.time(), rate=1_000_000, depth=1000)

    def close(self):
        pass


def make_worker(dur, **settings):
    srv = FakeSrv()
    w = W.Worker(srv)
    w.dev, w.state = FakeDev(dur), "ready"
    w.settings.update(settings)
    w.start()
    return w


def wait_for(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_interval_spacing():
    w = make_worker(0.1, interval_s=0.3, stop_after=3)
    try:
        w.post("start")
        assert wait_for(lambda: len(w.dev.starts) == 3 and not w.continuous, 5)
        d = np.diff(w.dev.starts)
        assert all(0.28 <= x <= 0.4 for x in d), d
        assert abs(w.stats["cycle_s"] - 0.3) < 0.08, w.stats
        assert w.stats["coverage"] < 0.01                        # 1 ms out of 0.3 s
        assert w.status()["next_capture_in"] is None             # run over
    finally:
        w.shutdown()


def test_interval_shorter_than_capture():
    w = make_worker(0.5, interval_s=0.3, stop_after=3)
    try:
        w.post("start")
        assert wait_for(lambda: len(w.dev.starts) == 3 and not w.continuous, 5)
        d = np.diff(w.dev.starts)
        assert all(0.48 <= x <= 0.6 for x in d), d               # back-to-back
    finally:
        w.shutdown()


def test_back_to_back_default():
    w = make_worker(0.05, stop_after=4)
    try:
        assert w.settings["interval_s"] == 0
        w.post("start")
        assert wait_for(lambda: len(w.dev.starts) == 4 and not w.continuous, 5)
        assert all(x < 0.15 for x in np.diff(w.dev.starts)), np.diff(w.dev.starts)
    finally:
        w.shutdown()


def test_stop_and_cancel_during_wait():
    for how in ("stop", "cancel", "settings"):
        w = make_worker(0.02, interval_s=30)
        try:
            w.post("start")
            assert wait_for(lambda: len(w.dev.starts) == 1 and w._waiting, 3)
            left = w.status()["next_capture_in"]
            assert 29 < left <= 30, left
            pushed = [m for m in w.srv.msgs if m["type"] == "status" and m.get("next_capture_in")]
            assert pushed, "no status with a countdown was pushed"
            t0 = time.monotonic()
            if how == "stop":
                w.post("stop")
            elif how == "cancel":                    # what POST /api/cancel does
                w.continuous = False
            else:                                    # shorter interval applies to the running wait
                w.post("settings", interval_s=0.2, stop_after=2)
            if how == "settings":
                assert wait_for(lambda: len(w.dev.starts) == 2 and not w.continuous, 2)
            else:
                assert wait_for(lambda: not w.continuous and not w._waiting, 1)
                assert len(w.dev.starts) == 1
                assert w.srv.msgs[-1]["type"] == "status" and w.srv.msgs[-1]["next_capture_in"] is None
            assert time.monotonic() - t0 < 0.5, (how, time.monotonic() - t0)
        finally:
            w.shutdown()


# ---------------------------------------------------------------------------
# HTTP API (own backend, --no-connect: the analyzer is never touched)
# ---------------------------------------------------------------------------

def http(method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.status, dict(r.headers), r.read()


def test_http_api():
    proc = subprocess.Popen([sys.executable, "-m", "webapp", "--port", str(PORT), "--no-connect"],
                            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert wait_for(lambda: _up(), 15), "backend did not start"
        st = json.loads(http("GET", "/api/status")[2])
        assert st["state"] == "disconnected" and st["settings"]["interval_s"] == 0
        assert "next_capture_in" in st
        n = json.loads(http("POST", "/api/recordings/load", {"name": REF})[2])["captures"]
        assert n == 20
        caps = json.loads(http("GET", "/api/captures")[2])
        # sizes of the reference captures (all channels have the same length there)
        samples = sum(min(s.n for s in load_capture_file(f)[1])
                      for f in sorted(glob.glob(os.path.join(REF_DIR, "cap_*.npz"))))
        code, hdr, data = http("POST", "/api/export", {"fmt": "bin"})
        assert code == 200 and len(data) == 2 * samples, (len(data), samples)
        assert "_20cap_20MHz_u16le.bin" in hdr["Content-Disposition"], hdr["Content-Disposition"]
        code, hdr, one = http("POST", "/api/export", {"fmt": "bin", "ids": [caps[0]["id"]]})
        assert len(one) == 2 * samples // 20 and one == data[:len(one)]
        try:
            http("POST", "/api/export", {"fmt": "xyz"})
            raise AssertionError("unknown format accepted")
        except urllib.error.HTTPError as e:
            assert e.code == 400
        for bad in (-1, 1e9, "abc"):
            try:
                http("POST", "/api/settings", {"interval_s": bad})
                raise AssertionError(f"interval {bad!r} accepted")
            except urllib.error.HTTPError as e:
                assert e.code == 400, e.code
        http("POST", "/api/settings", {"interval_s": 2.5})
        assert wait_for(lambda: json.loads(http("GET", "/api/status")[2])["settings"]["interval_s"] == 2.5, 3)
    finally:
        proc.terminate()
        proc.wait(10)


def _up():
    try:
        return http("GET", "/api/status")[0] == 200
    except Exception:
        return False


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            t0 = time.monotonic()
            try:
                fn()
                print(f"ok    {name}  ({time.monotonic() - t0:.1f} s)")
            except Exception as e:
                fails += 1
                print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print("all passed" if not fails else f"{fails} failed")
    sys.exit(1 if fails else 0)
