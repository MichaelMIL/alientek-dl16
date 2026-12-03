"""
Tests for the protocol auto-detection integration: decoder type "auto" in
analysis.run_decoders, the web backend's POST /api/captures/{id}/autodetect (cache, JSON
safety, argument checks) and the MCP helpers that turn a detected decoder into a call.
The detection itself is tested in tests/test_autodetect.py / test_autodetect_bus.py.

No analyzer needed: the HTTP part starts its own backend with --no-connect on port 8097
and imports the vendor sample uart_tx_115200.atkdl.

    python3 tests/test_autodetect_api.py          # or: python3 -m pytest tests/
"""
import json, os, subprocess, sys, time, types, urllib.request, urllib.error

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from atk import analysis as A
from atk import autodetect as AD

PORT = 8097
RATE = 10_000_000
UART_SAMPLE = os.path.join(ROOT, "data", "vendor_samples", "uart_tx_115200.atkdl")


def uart_signal(text: bytes, baud: int = 115200, rate: float = RATE, idle_s: float = 1e-3) -> A.Signal:
    """8N1, idle high, `idle_s` of idle before / between (one bit) / after the bytes."""
    bit = rate / baud
    lv, t, edges = 1, idle_s * rate, []
    for b in text:
        for v in [0] + [(b >> i) & 1 for i in range(8)] + [1, 1]:
            if v != lv:
                edges.append(round(t))
                lv = v
            t += bit
    return A.Signal(1, np.array(edges, np.int32), round(t + idle_s * rate))


def idle(n: int, level: int = 0) -> A.Signal:
    return A.Signal(level, np.zeros(0, np.int32), n)


def with_fake_detect(result_fn):
    """Run with atk.autodetect.detect replaced; returns a context-manager-like pair."""
    class Ctx:
        def __enter__(self):
            self.orig, self.calls = AD.detect, []

            def fake(signals, rate, channels=None, start=0, end=None, buses=True, min_confidence=0.5):
                self.calls.append({"channels": channels, "start": start, "end": end, "buses": buses})
                return result_fn(channels)
            AD.detect = fake
            return self

        def __exit__(self, *a):
            AD.detect = self.orig
    return Ctx()


UART_CAND = lambda ch: {
    "protocol": "uart", "label": "UART 115200 8N1", "confidence": 0.97, "channels": {"rx": ch},
    "params": {"baud": np.int64(115200)},
    "decoder": {"type": "uart", "name": "UART", "ch": {"rx": ch}, "baud": 115200, "data_bits": 8,
                "parity": "none", "stop_bits": 1, "invert": False, "fmt": "ascii"},
    "evidence": "5 frames", "preview": "hello"}
CLOCK_CAND = lambda ch: {"protocol": "clock", "label": "clock 1 kHz", "confidence": 0.8, "channels": {"clk": ch},
                         "params": {"freq": np.float64(1000.0)}, "decoder": None, "evidence": "periodic"}


def signals_uart_on(ch: int, text=b"hello") -> list:
    u = uart_signal(text)
    sigs = [idle(u.n) for _ in range(A.NCH)]
    sigs[ch] = u
    return sigs


# ---------------------------------------------------------------------------
# run_decoders "auto" (plumbing, fake detection)
# ---------------------------------------------------------------------------

def test_auto_rows_and_channels():
    sigs = signals_uart_on(3)
    sigs[5] = A.Signal(0, np.arange(100, sigs[3].n - 100, 5000, dtype=np.int32), sigs[3].n)

    def res(chans):
        best = [c for c in (UART_CAND(3) if 3 in chans else None, CLOCK_CAND(5) if 5 in chans else None) if c]
        return {"channels": {c: [] for c in chans}, "buses": [], "best": best, "idle": [], "ms": 1.0}
    with with_fake_detect(res) as f:
        ann = A.run_decoders(sigs, RATE, [{"type": "auto", "name": "Pin", "ch": {"0": 3, "1": 5}}])
        assert f.calls[0]["channels"] == [3, 5], f.calls
        rows = {a["row"] for a in ann}
        assert rows == {"Pin · UART 115200 8N1 RX", "Pin · clock 1 kHz"}, rows
        text = "".join(a["text"] for a in ann if a["row"].endswith(" RX"))
        assert text == "hello", text
        assert all(a["ch"] == 3 for a in ann if a["row"].endswith(" RX"))
        clk = [a for a in ann if a["row"] == "Pin · clock 1 kHz"]
        assert len(clk) == 1 and clk[0]["kind"] == "ctrl" and clk[0]["ch"] == 5 and clk[0]["text"] == "clock 1 kHz"
        assert [a["s"] for a in ann] == sorted(a["s"] for a in ann)
        # "channels" list form, duplicates / empty entries dropped
        A.run_decoders(sigs, RATE, [{"type": "auto", "channels": [5, "", 3, 3, -1]}])
        assert f.calls[-1]["channels"] == [3, 5], f.calls[-1]
        # default name is "AUTO"
        ann = A.run_decoders(sigs, RATE, [{"type": "auto", "channels": [3]}])
        assert {a["row"] for a in ann} == {"AUTO · UART 115200 8N1 RX"}


def test_auto_nothing_found_and_errors():
    sigs = signals_uart_on(3)
    nothing = lambda chans: {"channels": {c: [] for c in chans}, "buses": [], "best": [], "idle": list(chans), "ms": 0.1}
    with with_fake_detect(nothing):
        ann = A.run_decoders(sigs, RATE, [{"type": "auto", "name": "Auto", "channels": [3, 9]}])
        assert len(ann) == 1 and ann[0]["kind"] == "ctrl" and ann[0]["row"] == "Auto", ann
        assert ann[0]["text"] == "no protocol found on CH04, CH10", ann[0]
    # no channels / bad channel → one error annotation, other decoders still run
    ann = A.run_decoders(sigs, RATE, [{"type": "auto", "name": "Auto", "channels": []},
                                      {"type": "auto", "name": "Bad", "channels": [16]},
                                      {"type": "uart", "name": "U", "ch": {"rx": 3}, "baud": 115200}])
    errs = {a["row"]: a["text"] for a in ann if a["kind"] == "err"}
    assert set(errs) == {"Auto", "Bad"} and "no channels" in errs["Auto"], errs
    assert "".join(a["text"] for a in ann if a["row"] == "U RX") == "hello"

    def boom(chans):
        raise RuntimeError("detector broke")
    with with_fake_detect(boom):
        ann = A.run_decoders(sigs, RATE, [{"type": "auto", "name": "Auto", "channels": [3]}])
        assert ann[0]["kind"] == "err" and "detector broke" in ann[0]["text"], ann


def test_auto_window():
    sigs = signals_uart_on(3, b"abcdefgh")
    with with_fake_detect(lambda chans: {"channels": {}, "buses": [], "best": [UART_CAND(3)], "idle": [], "ms": 0}) as f:
        bit = RATE / 115200
        start, end = int(1e-3 * RATE + 11 * bit * 2), int(1e-3 * RATE + 11 * bit * 5)   # bytes 2 … 4
        ann = A.run_decoders(sigs, RATE, [{"type": "auto", "name": "A", "channels": [3], "start": start, "end": end}])
        assert f.calls[0]["start"] == start and f.calls[0]["end"] == end
        assert "".join(a["text"] for a in ann) == "cde", ann


def test_auto_real_detection():
    """The real atk.autodetect on a clean synthetic UART: decoded through the found decoder."""
    sigs = signals_uart_on(2, b"Hello, auto-detect! 0123456789 " * 4)
    ann = A.run_decoders(sigs, RATE, [{"type": "auto", "name": "Auto", "channels": [2]}])
    rows = {a["row"] for a in ann}
    assert any(r.startswith("Auto · UART") and "115200" in r for r in rows), rows
    text = "".join(a["text"] for a in ann if a["row"].startswith("Auto · UART") and a["kind"] == "data")
    assert "Hello, auto-detect!" in text, text
    # an idle channel → "no protocol found"
    ann = A.run_decoders(sigs, RATE, [{"type": "auto", "name": "Auto", "channels": [7]}])
    assert len(ann) == 1 and ann[0]["text"] == "no protocol found on CH08", ann


# ---------------------------------------------------------------------------
# Store.autodetect: JSON safety + cache (in-process, no HTTP)
# ---------------------------------------------------------------------------

def test_store_cache_and_json():
    from webapp import server as W
    st = W.Store()
    sigs = signals_uart_on(1)
    cap = types.SimpleNamespace(id=7, signals=sigs, rate=RATE)
    res = lambda chans: {"channels": {c: [UART_CAND(c)] for c in chans}, "buses": [], "best": [UART_CAND(1)],
                         "idle": [], "ms": np.float64(2.5), "extra": (np.int32(1), np.nan, np.bool_(True))}
    with with_fake_detect(res) as f:
        r = st.autodetect(cap, [1], 0, None, True)
        json.dumps(r, allow_nan=False)                         # plain Python types only
        assert r["channels"] == {"1": [json.loads(json.dumps(W.jsonable(UART_CAND(1))))]}
        assert r["best"][0]["params"]["baud"] == 115200 and type(r["best"][0]["params"]["baud"]) is int
        assert r["extra"] == [1, None, True]
        assert st.autodetect(cap, [1], 0, None, True) is r and len(f.calls) == 1     # cached
        st.autodetect(cap, [1], 0, None, False)
        assert len(f.calls) == 2                                                       # other args
        st.forget(7)
        st.autodetect(cap, [1], 0, None, True)
        assert len(f.calls) == 3
        st.set_glitch({})
        st.autodetect(cap, [1], 0, None, True)
        assert len(f.calls) == 4


def test_mcp_decoder_call():
    try:
        from mcp_server import server as M
    except ImportError as e:                    # mcp package not installed: nothing to test
        print(f"      (skipped: {e})")
        return
    assert M.decoder_call(UART_CAND(1)["decoder"]) == \
        "decode(protocol=\"uart\", rx=2, baud=115200, data_bits=8, parity='none', stop_bits=1, invert=False)"
    assert M.decoder_call({"type": "i2c", "ch": {"scl": 7, "sda": 6}}) == "decode(protocol=\"i2c\", scl=8, sda=7)"
    assert M.decoder_call({"type": "can", "ch": {"rx": 0}, "bitrate": 500000}) == "decode(protocol=\"can\", line=1, bitrate=500000)"
    assert M.decoder_call({"type": "sigrok", "ids": ["uart", "midi"], "ch": {"rx": 4}, "options": {"baudrate": 31250}}) == \
        'sigrok_decode(decoders=["uart", "midi"], channels={"rx": 5}, options={"baudrate": "31250"})'
    assert M.decoder_call(None) is None


# ---------------------------------------------------------------------------
# HTTP API (own backend, --no-connect: the analyzer is never touched)
# ---------------------------------------------------------------------------

def http(method, path, body=None, raw=None):
    data = raw if raw is not None else None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.status, json.loads(r.read())


def wait_for(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _up():
    try:
        return http("GET", "/api/status")[0] == 200
    except Exception:
        return False


def test_http_autodetect():
    proc = subprocess.Popen([sys.executable, "-m", "webapp", "--port", str(PORT), "--no-connect"],
                            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert wait_for(_up, 15), "backend did not start"
        with open(UART_SAMPLE, "rb") as f:
            cid = http("POST", "/api/import?name=uart_tx_115200.atkdl", raw=f.read())[1]["id"]
        code, r = http("POST", f"/api/captures/{cid}/autodetect", {})
        assert code == 200 and r["analysed"] == [0] and r["id"] == cid, r      # default: channels with edges
        assert set(r) >= {"channels", "buses", "best", "idle", "ms"}, r.keys()
        best = r["best"]
        assert best and best[0]["protocol"] == "uart" and best[0]["params"]["baud"] == 115200, best
        assert best[0]["decoder"]["ch"] in ({"rx": 0}, {"tx": 0}), best[0]["decoder"]
        t0 = time.monotonic()
        assert http("POST", f"/api/captures/{cid}/autodetect", {"channels": [0]})[1]["best"] == best
        assert time.monotonic() - t0 < 0.5                      # cached
        r = http("POST", f"/api/captures/{cid}/autodetect", {"channels": [0, 5], "buses": False})[1]
        assert r["analysed"] == [0, 5] and 5 in r["idle"], r
        for bad in ({"channels": [16]}, {"channels": ["x"]}, {"start": 100, "end": 50}):
            try:
                http("POST", f"/api/captures/{cid}/autodetect", bad)
                raise AssertionError(f"{bad} accepted")
            except urllib.error.HTTPError as e:
                assert e.code == 400, (bad, e.code)
        try:
            http("POST", "/api/captures/99999/autodetect", {})
            raise AssertionError("unknown capture accepted")
        except urllib.error.HTTPError as e:
            assert e.code == 404
        # the same through the decoder list: decoded text of the vendor sample
        ann = http("POST", f"/api/captures/{cid}/decode",
                   {"decoders": [{"type": "auto", "name": "Auto", "channels": [0]}]})[1]["ann"]
        rows = {a["row"] for a in ann}
        assert rows and all(x.startswith("Auto · UART") for x in rows), rows
        assert sum(a["kind"] == "data" for a in ann) > 10 and not any(a["kind"] == "err" for a in ann), ann[:5]
        assert all(a["ch"] == 0 for a in ann)
    finally:
        proc.terminate()
        proc.wait(10)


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
