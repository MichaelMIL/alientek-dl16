"""
mcp_server — MCP server for controlling the ATK DL16 Plus logic analyzer.

Lets an AI assistant (Claude Code, Claude Desktop, any MCP client) capture signals,
measure them, detect and decode protocols, watch a serial line, wait for activity, export
files and manage recordings.

It drives the analyzer through the web viewer's backend (webapp/server.py) over HTTP, so
everything it captures also shows up live in the browser UI. If the backend isn't
running, it is started automatically (and stopped again when the MCP session ends).

Run (stdio transport):
    myenv/bin/python3 -m mcp_server            # from the repository root
    myenv/bin/python3 mcp_server/server.py     # or by path, from anywhere

Register with Claude Code (from the repo root):
    claude mcp add atk-logic -- "$PWD/myenv/bin/python3" "$PWD/mcp_server/server.py"
or use the project's .mcp.json.

Environment:
    ATK_URL           backend URL               (default http://127.0.0.1:8080)
    ATK_AUTOSTART     "0" = never start backend (default 1)
    ATK_KEEP_SERVER   "1" = leave an auto-started backend running on exit
"""
from __future__ import annotations

import asyncio, atexit, json, os, subprocess, sys, time
from datetime import datetime
from typing import Literal

import aiohttp
from contextlib import asynccontextmanager

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from atk.paths import ROOT, FROZEN                                    # repository root / bundle folder
URL = os.environ.get("ATK_URL", "http://127.0.0.1:8080").rstrip("/")
AUTOSTART = os.environ.get("ATK_AUTOSTART", "1") != "0"
KEEP_SERVER = os.environ.get("ATK_KEEP_SERVER", "0") == "1"
NCH = 16
STD_BAUDS = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 74880,
             115200, 230400, 250000, 460800, 500000, 921600, 1000000, 2000000]

INSTRUCTIONS = """\
Controls an ALIENTEK ATK DL16 Plus 16-channel USB logic analyzer.

Facts:
- Channels are numbered 1-16 in every tool (CH01 = header pin 0 … CH16 = pin 15).
- Acquisition is configurable with configure_acquisition(): sample rate 1 MHz – 1 GHz
  (1 GHz needs ≤ 8 recorded channels), capture length, input threshold, which channels to
  record. Default 20 MHz × 500 ms, 1.6 V, all 16 channels.
- Hardware trigger: set_trigger({"2": "F"}) makes every capture wait for the condition
  (R rising, F falling, C any edge, 1 high, 0 low; all must hold) and keeps position_percent
  of the capture before it. clear_trigger() returns to free-running captures.
- PWM outputs: pwm_start(output 0/1, freq_hz, duty_percent) / pwm_stop(output).
- While rate × channels ≤ 320 MHz (20 MHz × 16, 50 MHz × 6 …) data streams in real time and
  captures can be long (49 s × 16 channels at 20 MHz); otherwise they are buffered on the device
  (what USB can't carry must fit in 3.5 Gbit: e.g. 22 s × 16 channels at 25 MHz, 0.45 s at 500 MHz)
  and take longer. rle=True (hardware compression)
  allows up to 2000 M samples of quiet signals.
- wait_for_uart(channel, text) is a software serial trigger.
- Continuous capture at the default settings records ~500 ms out of every ~650 ms.
- Captures are shared with the web UI (same server); capture_id defaults to the newest.

Typical flow: capture() → look at the activity summary → channel_stats() / read_waveform()
for details → detect_protocols() when the protocol or its settings are unknown → decode() for
protocols, or uart_monitor() to read a serial line over time.
wait_for_activity() catches an event (hardware trigger for one channel). Times in arguments are milliseconds from
the start of the capture."""

_session: aiohttp.ClientSession | None = None
_server_proc: subprocess.Popen | None = None


@asynccontextmanager
async def lifespan(_server):
    try:
        yield None
    finally:
        if _session is not None and not _session.closed:
            await _session.close()


mcp = MCPServer(name="atk-logic", title="ATK DL16 logic analyzer", instructions=INSTRUCTIONS,
                version="1.0.0", lifespan=lifespan)


def log(msg: str):
    print(f"[atk-mcp] {msg}", file=sys.stderr, flush=True)   # stdout is the MCP channel


# ---------------------------------------------------------------------------
# backend connection
# ---------------------------------------------------------------------------

def _stop_server():
    if _server_proc and _server_proc.poll() is None and not KEEP_SERVER:
        log("stopping auto-started web viewer backend")
        _server_proc.terminate()
        try:
            _server_proc.wait(5)
        except subprocess.TimeoutExpired:
            _server_proc.kill()


atexit.register(_stop_server)


async def _sess() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(base_url=URL, timeout=aiohttp.ClientTimeout(total=120))
    return _session


async def _alive(s: aiohttp.ClientSession) -> bool:
    try:
        async with s.get("/api/status", timeout=aiohttp.ClientTimeout(total=2)) as r:
            return r.status == 200
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return False


async def api() -> aiohttp.ClientSession:
    """HTTP session to the backend; starts the web viewer backend (python -m webapp) if it isn't running."""
    global _server_proc
    s = await _sess()
    if await _alive(s):
        return s
    if not AUTOSTART:
        raise ToolError(f"ATK backend not reachable at {URL} (start it: python3 -m webapp)")
    if _server_proc is None or _server_proc.poll() is not None:
        port = URL.rsplit(":", 1)[-1].split("/")[0]
        os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
        logf = open(os.path.join(ROOT, "data", "atk_server.log"), "a")
        log(f"starting web viewer backend on port {port}")
        dev = ["--device", os.environ["ATK_DEVICE"]] if os.environ.get("ATK_DEVICE") else []
        cmd = [sys.executable, "web"] if FROZEN else [sys.executable, "-m", "webapp"]   # release bundle: atk web
        _server_proc = subprocess.Popen([*cmd, "--port", port, *dev],
                                        cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL)
    for _ in range(100):
        await asyncio.sleep(0.2)
        if await _alive(s):
            return s
        if _server_proc.poll() is not None:
            break
    raise ToolError("could not start the web viewer backend — see data/atk_server.log")


async def request(method: str, path: str, *, params: dict | None = None, body: dict | None = None,
                  raw: bool = False, data: bytes | None = None):
    s = await api()
    q = {k: str(v) for k, v in (params or {}).items()} or None
    try:
        async with s.request(method, path, params=q, **({"data": data} if data is not None else {"json": body})) as r:
            data = await r.read()
            status_code = r.status
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
        raise ToolError(f"backend request {path} failed: {e}") from e
    if status_code >= 400:
        raise ToolError(f"{path}: {status_code} {data.decode(errors='replace')}")
    return data if raw else (json.loads(data) if data else {})


async def get(path: str, **params):
    return await request("GET", path, params=params)


async def post(path: str, body: dict | None = None):
    return await request("POST", path, body=body or {})


async def post_raw(path: str, body: dict) -> bytes:
    return await request("POST", path, body=body, raw=True)


async def status() -> dict:
    return await get("/api/status")


async def ensure_ready(timeout: float = 60) -> dict:
    """Wait until the analyzer is booted; trigger a connect if needed."""
    st = await status()
    if st["state"] in ("disconnected", "error"):
        await post("/api/connect")
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = await status()
        if st["state"] in ("ready", "capturing"):
            return st
        if st["state"] == "error":
            raise ToolError(f"analyzer error: {st.get('message')}")
        await asyncio.sleep(0.3)
    raise ToolError(f"analyzer not ready after {timeout:.0f} s (state {st['state']})")


async def settle(settings: dict | None = None, timeout: float = 4.0):
    """Wait until the worker has stopped the run (and applied `settings`) — commands are
    queued behind a capture that may still be in flight."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = await status()
        if not st["continuous"] and st["state"] != "capturing" and \
                all(st["settings"].get(k) == v for k, v in (settings or {}).items()):
            return st
        await asyncio.sleep(0.15)
    return await status()


def _normalise(body: dict) -> dict:
    """Settings as the backend will store them (for settle-checks)."""
    out = dict(body)
    if "depth" in out:
        out["depth"] = max(8, -(-int(out["depth"]) // 8) * 8)
    if "threshold_v" in out:
        out["threshold_v"] = round(float(out["threshold_v"]), 1)
    if "channels" in out:
        ch = sorted({int(c) for c in out["channels"] or []})
        out["channels"] = [] if len(ch) == NCH else ch
    if "trigger" in out:
        out["trigger"] = {str(k): str(v).upper() for k, v in (out["trigger"] or {}).items()
                          if str(v).upper() != "X"}
    if "trigger_position" in out:
        out["trigger_position"] = min(1.0, max(0.0, float(out["trigger_position"])))
    if "glitch" in out:
        out["glitch"] = {str(int(c)): float(ns) for c, ns in (out["glitch"] or {}).items() if float(ns) > 0}
    if "gapless" in out:
        out["gapless"] = bool(out["gapless"])
    if "rle" in out:
        out["rle"] = bool(out["rle"])
    if "trigger_timeout" in out:
        out["trigger_timeout"] = min(3600.0, max(0.5, float(out["trigger_timeout"])))
    if "interval_s" in out:
        out["interval_s"] = round(float(out["interval_s"] or 0), 3)
    return out


def no_interval(settings: dict) -> dict:
    """{"interval_s": 0} if the backend has a pause between continuous captures set (tools that
    run continuously for a while want captures back-to-back), else {}."""
    return {"interval_s": 0.0} if settings.get("interval_s") else {}


async def apply_settings(body: dict, timeout: float = 8.0) -> dict:
    """POST settings and wait until the backend reports them (commands are applied in
    order by the device worker, so a fixed delay can read stale values)."""
    await post("/api/settings", body)
    want = _normalise(body)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = await status()
        if all(st["settings"].get(k) == v for k, v in want.items()):
            return st
        await asyncio.sleep(0.1)
    raise ToolError("the backend did not apply the settings — see analyzer_status / the web UI log")


async def captures() -> list[dict]:
    return await get("/api/captures")


async def resolve_capture(capture_id: int | None) -> dict:
    caps = await captures()
    if not caps:
        raise ToolError("no captures in memory yet — call capture() first")
    if capture_id is None:
        return caps[-1]
    for c in caps:
        if c["id"] == capture_id:
            return c
    raise ToolError(f"capture {capture_id} is not in memory (have ids {caps[0]['id']}…{caps[-1]['id']})")


async def wait_new_capture(after_id: int, timeout: float) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        caps = await captures()
        new = [c for c in caps if c["id"] > after_id]
        if new:
            return new[0]
        st = await status()
        if st["state"] == "error":
            raise ToolError(f"analyzer error: {st.get('message')}")
        await asyncio.sleep(0.15)
    raise ToolError(f"no capture arrived within {timeout:.0f} s")


# ---------------------------------------------------------------------------
# formatting helpers
# ---------------------------------------------------------------------------

def ch_ok(ch: int) -> int:
    if not 1 <= int(ch) <= NCH:
        raise ToolError(f"channel must be 1..{NCH}, got {ch}")
    return int(ch) - 1


def chans_or_all(channels: list[int] | None) -> list[int]:
    return [ch_ok(c) for c in channels] if channels else list(range(NCH))


def ft(s: float) -> str:
    a = abs(s)
    if a < 1e-6:
        return f"{s * 1e9:.0f} ns"
    if a < 1e-3:
        return f"{s * 1e6:.2f} µs"
    if a < 1:
        return f"{s * 1e3:.3f} ms"
    return f"{s:.3f} s"


def rate_of(meta: dict) -> float:
    return float(meta.get("rate") or 20_000_000)


def fr(hz: float) -> str:
    return f"{hz / 1e6:g} MS/s" if hz >= 1e6 else f"{hz / 1e3:g} kS/s"


def ff(hz: float) -> str:
    return f"{hz / 1e6:.4g} MHz" if hz >= 1e6 else f"{hz / 1e3:.4g} kHz" if hz >= 1e3 else f"{hz:.4g} Hz"


def wall(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M:%S.%f")[:-3]


def baud_guess(min_pulse_s: float, sample_period_s: float = 0.0) -> int | None:
    """Nearest standard baud rate whose bit time matches the shortest pulse, allowing 6 %
    plus one sample period of quantisation."""
    if not min_pulse_s:
        return None
    best = min(STD_BAUDS, key=lambda x: abs(1 / x - min_pulse_s))
    return best if abs(1 / best - min_pulse_s) <= 0.06 / best + sample_period_s else None


TRIGGER_NAMES = {"R": "rising", "F": "falling", "C": "any edge", "1": "high", "0": "low"}


def trigger_text(trig: dict) -> str:
    return " AND ".join(f"CH{int(c) + 1:02d} {TRIGGER_NAMES.get(v, v)}" for c, v in trig.items())


def describe_channel(c: int, s: dict, rate: float = 20e6) -> str:
    name = f"CH{c + 1:02d}"
    if not s["edges"]:
        return f"{name}: idle {'HIGH' if s['initial_level'] else 'LOW'}"
    parts = [f"{name}: {s['edges']} edges, high {s['high_fraction'] * 100:.1f} %"]
    if s.get("periodic"):
        parts.append(f"periodic {ff(s['frequency_hz'])}" + (f", duty {s['duty_cycle'] * 100:.1f} %" if "duty_cycle" in s else ""))
    if "min_pulse_s" in s:
        parts.append(f"min pulse {ft(s['min_pulse_s'])}")
        b = baud_guess(s["min_pulse_s"], 1 / rate)
        if b and not s.get("periodic"):
            parts.append(f"looks like UART ~{b} baud (idle {'high' if s['initial_level'] else 'low'})")
    parts.append(f"activity {ft(s['first_edge_s'])} → {ft(s['last_edge_s'])}")
    return " · ".join(parts)


async def capture_summary(meta: dict, channels: list[int] | None = None) -> str:
    st = await get(f"/api/captures/{meta['id']}/stats")
    chs = {int(k): v for k, v in st["channels"].items()}
    want = chans_or_all(channels)
    enabled = set(meta.get("enabled") or range(NCH))
    off = [c for c in want if c not in enabled]
    want = [c for c in want if c in enabled]
    active = [c for c in want if chs[c]["edges"]]
    idle_hi = [c for c in want if not chs[c]["edges"] and chs[c]["initial_level"]]
    idle_lo = [c for c in want if not chs[c]["edges"] and not chs[c]["initial_level"]]
    lines = [f"Capture id {meta['id']} (#{meta['seq']}) at {wall(meta['t'])} — {meta['dur'] * 1e3:.0f} ms @ {fr(rate_of(meta))}"
             + (f", {meta['gap_ms']:.0f} ms after the previous capture" if meta.get("gap_ms") else "")]
    if active:
        lines.append("Active channels:")
        lines += ["  " + describe_channel(c, chs[c], rate_of(meta)) for c in active]
    else:
        lines.append("No activity on the requested channels.")
    rng = lambda cs: ", ".join(f"CH{c + 1:02d}" for c in cs)
    if idle_hi:
        lines.append(f"Idle high: {rng(idle_hi)}")
    if idle_lo:
        lines.append(f"Idle low: {rng(idle_lo)}")
    if off:
        lines.append(f"Not recorded: {rng(off)}")
    if meta.get("truncated"):
        lines.append("Truncated: the analyzer's memory filled up, the capture is shorter than requested")
    return "\n".join(lines)


def decoder_config(protocol, rx, tx, baud, data_bits, parity, stop_bits, invert, clk, mosi, miso,
                   cs, cpol, cpha, bits, scl, sda, fmt, line=None, bitrate=500_000, sample_point=0.75,
                   overdrive=False, order="GRB") -> dict:
    opt = lambda v: "" if v is None else ch_ok(v)
    if protocol == "uart":
        if rx is None and tx is None:
            raise ToolError("uart needs rx and/or tx channel")
        return {"type": "uart", "name": "UART", "ch": {"rx": opt(rx), "tx": opt(tx)}, "baud": baud,
                "data_bits": data_bits, "parity": parity, "stop_bits": stop_bits, "invert": invert,
                "fmt": fmt or "ascii"}
    if protocol == "spi":
        if clk is None:
            raise ToolError("spi needs clk")
        return {"type": "spi", "name": "SPI", "ch": {"clk": opt(clk), "mosi": opt(mosi), "miso": opt(miso),
                "cs": opt(cs)}, "cpol": cpol, "cpha": cpha, "bits": bits, "fmt": fmt or "hex"}
    if protocol == "i2c":
        if scl is None or sda is None:
            raise ToolError("i2c needs scl and sda")
        return {"type": "i2c", "name": "I2C", "ch": {"scl": ch_ok(scl), "sda": ch_ok(sda)}, "fmt": fmt or "hex"}
    if protocol == "can":
        if line is None and rx is None:
            raise ToolError("can needs line (or rx): the CAN_RX logic channel")
        return {"type": "can", "name": "CAN", "ch": {"rx": ch_ok(line if line is not None else rx)},
                "bitrate": bitrate, "sample_point": sample_point, "fmt": fmt or "hex"}
    if protocol == "onewire":
        if line is None:
            raise ToolError("onewire needs line (the data channel)")
        return {"type": "onewire", "name": "1-Wire", "ch": {"data": ch_ok(line)}, "overdrive": overdrive,
                "fmt": fmt or "hex"}
    if protocol == "ws2812":
        if line is None:
            raise ToolError("ws2812 needs line (the data channel)")
        return {"type": "ws2812", "name": "WS2812", "ch": {"data": ch_ok(line)}, "order": order}
    raise ToolError(f"unknown protocol {protocol}")


OWN = {"uart": ("rx", "tx"), "spi": ("clk", "mosi", "miso", "cs"), "i2c": ("scl", "sda"), "can": ("rx",),
       "onewire": ("data",), "ws2812": ("data",)}


def match_decoder(protocol: str, channels: dict[str, int], options: dict) -> dict:
    """A run_decoders config from a protocol name, its channel roles (1-16) and options: our own
    decoder where there is one, else the protocol library (lower layers are added there)."""
    ch = {k: ch_ok(v) for k, v in channels.items()}
    if protocol in OWN:
        bad = [k for k in ch if k not in OWN[protocol]]
        if bad:
            raise ToolError(f"{protocol} channels are {', '.join(OWN[protocol])} (not {', '.join(bad)})")
        return {"type": protocol, "name": protocol.upper(), "ch": ch, **options}
    return {"type": "sigrok", "name": protocol, "ids": [protocol], "ch": ch, "options": options}


def uart_text(ann: list[dict]) -> dict[str, str]:
    rows: dict[str, str] = {}
    for a in ann:
        v = a.get("val")
        t = a["text"]
        rows[a["row"]] = rows.get(a["row"], "") + (
            "\n" if v == 10 else "" if v == 13 else t if len(t) == 1 else f"<{t}>")
    return rows


# ---------------------------------------------------------------------------
# tools — device
# ---------------------------------------------------------------------------

@mcp.tool()
async def analyzer_status() -> str:
    """Analyzer connection state (and its LED: red = not connected, green = connected,
    blue = capturing), firmware, acquisition settings, run statistics and the number of
    captures in memory. Also returns the web UI address."""
    st = await status()
    caps = await captures()
    s = st.get("stats") or {}
    acq = st["settings"]
    rec = acq.get("channels") or []
    pwm = acq.get("pwm") or {}
    pwm_txt = ", ".join(f"PWM{k} {v['freq']:g} Hz {v['duty']:g} %" for k, v in pwm.items() if v) or "off"
    trig = acq.get("trigger") or {}
    led = st.get("led") or {"ready": "green", "capturing": "blue"}.get(st["state"], "red")
    led_txt = {"green": "green (connected)", "blue": "blue (capturing)"}.get(led, "red (not connected)")
    lines = [f"State: {st['state']}" + (f" ({st['message']})" if st.get("message") else ""),
             f"Analyzer LED: {led_txt}",
             "Device: ATK " + (st.get("device") or "DL16 (not connected)") + (f" at USB {st['location']}" if st.get("location") else ""),
             f"Acquisition: {fr(acq['sample_rate'])}, {acq['depth']:,} samples "
             f"= {ft(acq['depth'] / acq['sample_rate'])} per capture, threshold {acq['threshold_v']} V"
             + (", RLE compression on" if acq.get("rle") else ""),
             "Recorded channels: " + (", ".join(f"CH{c + 1:02d}" for c in rec) if rec else "all 16"),
             "Hardware trigger: " + (f"{trigger_text(trig)} · {acq.get('trigger_position', 0.1) * 100:g} % pre-trigger · "
                                     f"waits {acq.get('trigger_timeout', 10):g} s" if trig else "none (free-running)"),
             "Glitch filter: " + (", ".join(f"CH{int(c) + 1:02d} ≤ {ns:g} ns" for c, ns in (acq.get("glitch") or {}).items()) or "off"),
             f"PWM outputs: {pwm_txt}",
             f"Continuous run: {'ON' if st['continuous'] else 'off'}"
             + (f", next capture in {st['next_capture_in']:.1f} s" if st.get("next_capture_in") else "")
             + (f" · one capture every {acq['interval_s']:g} s" if acq.get("interval_s") else " · back-to-back")
             + f" · recording to disk: {st['recording'] or 'off'}",
             f"Captures in memory: {len(caps)}" + (f" (ids {caps[0]['id']}…{caps[-1]['id']})" if caps else ""),
             f"Stats: {s.get('captures', 0)} captures, {s.get('skipped', 0)} skipped, {s.get('errors', 0)} errors"
             + (f", cycle {s['cycle_s']:.2f} s, coverage {s['coverage'] * 100:.0f} %" if s.get("cycle_s") else ""),
             f"Other settings: re-arm {acq['rearm']}, keep {acq['keep']}, stop_after {acq['stop_after'] or 'never'}, "
             f"memory {acq['max_captures']} captures",
             f"Web UI: {URL}"]
    return "\n".join(lines)


@mcp.tool()
async def connect_analyzer(allow_vendor_init: bool = False) -> str:
    """(Re)connect and boot the analyzer. No vendor software is needed; allow_vendor_init=True
    enables an old fallback that launches ATK-Logic once if the device does not answer."""
    await post("/api/connect", {"allow_atk": allow_vendor_init})
    await asyncio.sleep(0.5)
    st = await ensure_ready(90)
    return f"Analyzer ready — {st.get('device')}"


@mcp.tool()
async def capture(channels: list[int] | None = None) -> str:
    """Take one 500 ms capture of all 16 channels and summarise the activity: per active
    channel the edge count, duty, frequency (if periodic), shortest pulse and a UART baud
    guess. `channels` (1-16) limits the summary, not the capture."""
    st = await ensure_ready()
    caps = await captures()
    last = caps[-1]["id"] if caps else 0
    if not st["continuous"]:
        await post("/api/capture")
    acq = st["settings"]
    wait = 10 + 1.5 * (acq["depth"] / acq["sample_rate"] + acq["depth"] * 2 / 30e6)
    if acq.get("trigger"):
        wait += acq.get("trigger_timeout", 10)
    try:
        meta = await wait_new_capture(last, wait)
    except ToolError:
        if not st["continuous"]:
            await post("/api/cancel")
        if acq.get("trigger"):
            names = {"R": "rising", "F": "falling", "C": "any edge", "1": "high", "0": "low"}
            desc = " AND ".join(f"CH{int(c) + 1:02d} {names.get(v, v)}" for c, v in acq["trigger"].items())
            raise ToolError(f"trigger did not fire ({desc}) within {acq.get('trigger_timeout', 10):g} s — "
                            "check the condition, or clear_trigger()")
        raise
    return await capture_summary(meta, channels)


@mcp.tool()
async def configure_acquisition(sample_rate_mhz: float | None = None, duration_ms: float | None = None,
                                threshold_v: float | None = None, channels: list[int] | None = None,
                                rle: bool | None = None) -> str:
    """Set the acquisition for subsequent captures. sample_rate_mhz: one of 1, 2, 4, 5, 10, 20,
    25, 40, 50, 100, 200, 250, 500, 1000 (1000 needs ≤ 8 channels). duration_ms: capture length
    (depth = rate × duration; while rate × channels ≤ 320 MHz data streams: up to 49 s on 16 channels at
    20 MHz, more with fewer; faster: e.g. 22 s × 16 channels at 25 MHz, 0.45 s at 500 MHz — the backend
    checks the limit). threshold_v: input threshold,
    −5 … +5 V (1.6 V suits 3.3 V logic). channels: channels to record (1-16; [] = all) — the
    device sends only these, so fewer channels = less data; 1000 MHz needs ≤ 8.
    rle: hardware compression — up to 2000 M samples of quiet signals (e.g. 100 s at 20 MHz);
    the capture ends early ("Truncated") if the device memory fills up. Omitted values are kept."""
    st = (await status())["settings"]
    rle = bool(st.get("rle")) if rle is None else rle
    rate = int(round(sample_rate_mhz * 1e6)) if sample_rate_mhz is not None else int(st["sample_rate"])
    allowed = (await status()).get("rates") or []
    if allowed and rate not in allowed:
        raise ToolError(f"unsupported sample rate {sample_rate_mhz} MHz; choose from "
                        f"{', '.join(f'{r / 1e6:g}' for r in allowed)}")
    dur = duration_ms if duration_ms is not None else st["depth"] / st["sample_rate"] * 1e3
    depth = max(8, int(round(rate * dur / 1e3)))
    body = {"sample_rate": rate, "depth": depth, "rle": rle}
    if threshold_v is not None:
        body["threshold_v"] = threshold_v
    if channels is not None:
        body["channels"] = [ch_ok(c) for c in channels]
    new = (await apply_settings(body))["settings"]
    note = " (buffered on the device — captures take longer)" if rate * (len(new.get("channels") or []) or NCH) > 320_000_000 else ""
    rec = new.get("channels") or []
    chs = ", ".join(f"CH{c + 1:02d}" for c in rec) if rec else "all 16 channels"
    return (f"Acquisition: {fr(new['sample_rate'])}, {new['depth']:,} samples per channel = "
            f"{ft(new['depth'] / new['sample_rate'])}, threshold {new['threshold_v']} V, recording {chs}{', RLE on' if new.get('rle') else ''}{note}")


@mcp.tool()
async def set_trigger(conditions: dict[str, str], position_percent: float = 10.0,
                      wait_s: float = 10.0) -> str:
    """Hardware trigger for all following captures. conditions: {channel (1-16): condition}
    with R = rising edge, F = falling edge, C = any edge, 1 = high, 0 = low — all must hold
    at the same time. position_percent: part of the capture recorded before the trigger.
    wait_s: how long a capture waits for the trigger before giving up."""
    trig = {}
    for k, v in conditions.items():
        v = str(v).upper().strip()
        if v not in ("R", "F", "C", "1", "0"):
            raise ToolError(f"condition for channel {k} must be R, F, C, 1 or 0 (got {v!r})")
        trig[str(ch_ok(int(k)))] = v
    if not trig:
        raise ToolError("give at least one condition, or use clear_trigger()")
    await apply_settings({"trigger": trig, "trigger_position": position_percent / 100,
                                 "trigger_timeout": wait_s})
    names = {"R": "rising", "F": "falling", "C": "any edge", "1": "high", "0": "low"}
    desc = " AND ".join(f"CH{int(c) + 1:02d} {names[v]}" for c, v in trig.items())
    return f"Trigger set: {desc}; {position_percent:g} % pre-trigger; waits up to {wait_s:g} s per capture."


@mcp.tool()
async def clear_trigger() -> str:
    """Remove the hardware trigger (captures start immediately again)."""
    await apply_settings({"trigger": {}})
    return "Trigger cleared — captures start immediately."


@mcp.tool()
async def pwm_start(output: int, freq_hz: float, duty_percent: float = 50.0) -> str:
    """Drive a PWM output of the analyzer (output 0 = header pin PWM0, 1 = PWM1; 3.3 V,
    1 Hz … 20 MHz, resolution 5 ns). Useful as a test signal or clock."""
    if output not in (0, 1):
        raise ToolError("output must be 0 or 1")
    await ensure_ready()
    await post("/api/pwm", {"channel": output, "freq": freq_hz, "duty": duty_percent})
    p = None
    for _ in range(40):
        p = (await status())["settings"].get("pwm", {}).get(str(output))
        if p and p["freq"] == float(freq_hz) and p["duty"] == float(duty_percent):
            break
        await asyncio.sleep(0.1)
    if not p:
        raise ToolError("PWM was rejected — check the frequency (1 Hz … 20 MHz) and duty (0 … 100 %)")
    return f"PWM{output} running: {p['freq']:g} Hz, {p['duty']:g} % duty"


@mcp.tool()
async def pwm_stop(output: int | None = None) -> str:
    """Stop PWM output 0, 1, or both (omit output)."""
    chans = (0, 1) if output is None else (output,)
    for ch in chans:
        await post("/api/pwm", {"channel": ch, "stop": True})
    for _ in range(40):
        pwm = (await status())["settings"].get("pwm", {})
        if all(not pwm.get(str(ch)) for ch in chans):
            break
        await asyncio.sleep(0.1)
    return "PWM stopped" + ("" if output is None else f" on PWM{output}")


@mcp.tool()
async def start_continuous(keep: Literal["all", "activity", "decoded"] = "all", trigger_channels: list[int] | None = None,
                           stop_after: int = 0, stop_on_activity: bool = False, interval_s: float = 0,
                           gapless: bool = False, match_protocol: str | None = None,
                           match_channels: dict[str, int] | None = None, match_options: dict | None = None,
                           match: str | None = None) -> str:
    """Start continuous captures: back-to-back (≈1.5 per second) or, with interval_s > 0, one
    capture every interval_s seconds (counted from the start of the previous capture; a capture
    that takes longer is followed immediately) — e.g. interval_s=60 to log a slow signal once a
    minute. keep="activity" discards captures without edges on trigger_channels (all channels if
    empty). stop_after>0 stops automatically; stop_on_activity stops at the first capture with
    activity. gapless=True: roll mode — one continuous stream cut into 0.5 s captures with no
    sample lost (rate × channels ≤ 320 MHz; trigger, interval and RLE are not used). Captures
    appear in the web UI.
    keep="decoded" is a software trigger on any protocol: only captures whose decoded data
    contains `match` are kept (with stop_on_activity: stop at the first). match_protocol is ours
    (uart, spi, i2c, can, onewire, ws2812) or any protocol library id (eeprom24xx, modbus, …);
    match_channels its channel roles → 1-16, e.g. {"scl": 8, "sda": 7}; match_options its
    settings, e.g. {"baud": 9600} or {"bitrate": 125000}. match: text ("hello", case-insensitive)
    or bytes in a row starting with 0x ("0x50 10": I²C address 0x50 then 0x10)."""
    if not 0 <= interval_s <= 86400:
        raise ToolError("interval_s must be 0 … 86400")
    extra = {}
    if keep == "decoded":
        if not (match_protocol and match_channels and match):
            raise ToolError('keep="decoded" needs match_protocol, match_channels and match')
        extra["keep_decoded"] = {"decoder": match_decoder(match_protocol, match_channels, match_options or {}),
                                 "match": match}
    await ensure_ready()
    await apply_settings({"keep": keep, "keep_channels": chans_or_all(trigger_channels) if trigger_channels else [],
                                 "stop_after": stop_after, "stop_on_activity": stop_on_activity,
                                 "interval_s": interval_s, "gapless": gapless, **extra})
    await post("/api/start")
    return (f"Continuous capture started (keep={keep}" + (f" '{match}' in {match_protocol}" if keep == "decoded" else "")
            + f", stop_after={stop_after or 'never'}, "
            f"stop_on_activity={stop_on_activity}, "
            + ("gap-free roll mode)." if gapless else f"one capture every {interval_s:g} s)." if interval_s
               else "back-to-back)."))


@mcp.tool()
async def stop_continuous() -> str:
    """Stop a continuous run."""
    await post("/api/stop")
    st = await settle()
    return f"Stopped. {st['stats'].get('captures', 0)} captures taken in total; {len(await captures())} in memory."


@mcp.tool()
async def wait_for_activity(channels: list[int] | None = None, timeout_s: float = 30,
                            mode: Literal["auto", "hardware", "software"] = "auto",
                            pre_trigger_percent: float = 10.0) -> str:
    """Catch an event you are about to cause (button press, boot message …): capture until
    `channels` (1-16; any channel if empty) show activity, then summarise that capture.
    mode "hardware" (default for a single channel): the analyzer's own trigger on any edge
    of that channel — the event lands exactly at pre_trigger_percent of the capture.
    mode "software" (default for several / all channels): continuous captures until one
    has edges (the event can fall into a gap between captures)."""
    await ensure_ready()
    old = (await status())["settings"]
    want = chans_or_all(channels)
    caps = await captures()
    last = caps[-1]["id"] if caps else 0
    hardware = mode == "hardware" or (mode == "auto" and channels is not None and len(want) == 1)
    if hardware:
        if len(want) != 1:
            raise ToolError("hardware mode needs exactly one channel (the trigger ANDs conditions)")
        keys = ("trigger", "trigger_position", "trigger_timeout")
        await apply_settings({"trigger": {str(want[0]): "C"},
                                     "trigger_position": pre_trigger_percent / 100,
                                     "trigger_timeout": timeout_s})
        try:
            await post("/api/capture")
            acq = (await status())["settings"]
            wait = timeout_s + 10 + 1.5 * (acq["depth"] / acq["sample_rate"] + acq["depth"] * 2 / 30e6)
            try:
                meta = await wait_new_capture(last, wait)
            except ToolError:
                return f"No edge on CH{want[0] + 1:02d} within {timeout_s:.0f} s."
        finally:
            restore = {k: old[k] for k in keys}
            await apply_settings(restore)
            await settle(restore)
        return (f"Triggered by the hardware trigger (any edge on CH{want[0] + 1:02d}, "
                f"{pre_trigger_percent:g} % pre-trigger).\n" + await capture_summary(meta, channels))
    await apply_settings({"keep": "activity", "keep_channels": want if channels else [],
                                 "stop_after": 0, "stop_on_activity": True, **no_interval(old)})
    await post("/api/start")
    try:
        meta = await wait_new_capture(last, timeout_s)
    except ToolError:
        await post("/api/stop")
        return f"No activity on {', '.join(f'CH{c + 1:02d}' for c in want) if channels else 'any channel'} within {timeout_s:.0f} s."
    finally:
        restore = {k: old[k] for k in ("keep", "keep_channels", "stop_after", "stop_on_activity", *no_interval(old))}
        await post("/api/stop")
        await apply_settings(restore)
        await settle(restore)
    return "Triggered (software: first capture with activity).\n" + await capture_summary(meta, channels)


@mcp.tool()
async def set_glitch_filter(width_ns: float, channels: list[int] | None = None) -> str:
    """Glitch filter: ignore pulses up to width_ns on `channels` (1-16; all if empty) in every
    view, measurement, decode and export — also for captures already in memory. 0 turns it off
    for those channels. Recordings on disk keep the original data."""
    if not 0 <= width_ns <= 1e9:
        raise ToolError("width_ns must be 0 … 1e9")
    cur = dict((await status())["settings"].get("glitch") or {})
    for c in chans_or_all(channels):
        cur[str(c)] = width_ns
    new = (await apply_settings({"glitch": cur}))["settings"]["glitch"]
    return "Glitch filter: " + (", ".join(f"CH{int(c) + 1:02d} ≤ {ns:g} ns" for c, ns in sorted(new.items(), key=lambda x: int(x[0]))) or "off")


@mcp.tool()
async def find_waveform(conditions: dict[str, str], capture_id: int | None = None, start_ms: float = 0,
                        end_ms: float | None = None, limit: int = 50) -> str:
    """Search a capture for places where all conditions hold at once. conditions: {channel (1-16):
    R rising | F falling | C any edge | 1 high | 0 low}, e.g. {"2": "F", "3": "1"}. Two edge
    conditions must fall on the same sample. With levels only: where the combination begins."""
    cond = {}
    for k, v in conditions.items():
        v = str(v).upper().strip()
        if v not in ("R", "F", "C", "1", "0"):
            raise ToolError(f"condition for channel {k} must be R, F, C, 1 or 0 (got {v!r})")
        cond[str(ch_ok(int(k)))] = v
    if not cond:
        raise ToolError("give at least one condition")
    meta = await resolve_capture(capture_id)
    rate = rate_of(meta)
    limit = max(1, min(1000, limit))
    r = await get(f"/api/captures/{meta['id']}/find", cond=json.dumps(cond), start=int(start_ms * rate / 1e3),
                  end=int((meta["dur"] * 1e3 if end_ms is None else end_ms) * rate / 1e3), limit=limit)
    head = f"{trigger_text(cond)}: {r['total']} matches in capture id {meta['id']}"
    if r["total"] > limit:
        head += f" (first {limit})"
    return "\n".join([head] + [f"  {t / rate * 1e3:.6f} ms" for t in r["hits"]])


@mcp.tool()
async def wait_for_uart(channel: int, text: str | None = None, hex_bytes: str | None = None,
                        baud: int = 115200, timeout_s: float = 30) -> str:
    """Software serial trigger: capture until the UART (8N1) on `channel` (1-16) contains `text`
    or `hex_bytes` (e.g. "48 65 0a"), then summarise that capture and give the match times.
    Each capture is started by the analyzer's hardware trigger on a falling edge (start bit)
    with 10 % pre-trigger; a message that falls between two captures, or past the capture
    length, can be missed."""
    if (text is None) == (hex_bytes is None):
        raise ToolError("give either text or hex_bytes")
    try:
        data = text.encode() if text is not None else bytes.fromhex(hex_bytes.replace("0x", "").replace(",", " "))
    except ValueError:
        raise ToolError(f"bad hex_bytes {hex_bytes!r}")
    if not data:
        raise ToolError("nothing to search for")
    if baud <= 0:
        raise ToolError("baud must be positive")
    ch0 = ch_ok(channel)
    await ensure_ready()
    old = (await status())["settings"]
    if old.get("channels") and ch0 not in old["channels"]:
        raise ToolError(f"CH{channel:02d} is not recorded — see configure_acquisition(channels=…)")
    if old["sample_rate"] < baud * 4:
        raise ToolError(f"sample rate {fr(old['sample_rate'])} is too low for {baud} baud")
    caps = await captures()
    last = caps[-1]["id"] if caps else 0
    restore = {k: old[k] for k in ("keep", "keep_uart", "stop_after", "stop_on_activity", "trigger",
                                   "trigger_position", "trigger_timeout", *no_interval(old))}
    try:
        await apply_settings({"keep": "uart", "keep_uart": {"ch": ch0, "baud": baud, "data": data.hex()},
                              "stop_after": 0, "stop_on_activity": True, "trigger": {str(ch0): "F"},
                              **no_interval(old),
                              "trigger_position": 0.1, "trigger_timeout": min(3600.0, max(0.5, timeout_s))})
        await post("/api/start")
        meta = None
        try:
            meta = await wait_new_capture(last, timeout_s)
        except ToolError as e:
            if "no capture arrived" not in str(e):
                raise
    finally:
        await post("/api/cancel")
        await apply_settings(restore)
        await settle(restore)
    if meta is None:
        return f"{data!r} not seen on CH{channel:02d} at {baud} baud within {timeout_s:g} s."
    r = await post(f"/api/captures/{meta['id']}/decode",
                   {"decoders": [{"type": "uart", "name": "UART", "ch": {"rx": ch0}, "baud": baud, "fmt": "hex"}]})
    ann = r["ann"]
    vals = bytes(a["val"] & 0xFF for a in ann)
    hits, i = [], vals.find(data)
    while i >= 0:
        hits.append(ft(ann[i]["s"] / rate_of(meta)))
        i = vals.find(data, i + 1)
    return (f"Matched {data!r} on CH{channel:02d} at {', '.join(hits[:10])} of the capture.\n"
            + await capture_summary(meta, [channel]))


@mcp.tool()
async def pwm_loopback_test(output: int = 0, channel: int = 3, freq_hz: float = 1000.0,
                            duty_percent: float = 25.0) -> str:
    """Self-test with a jumper from a PWM pin to a channel input: drive PWM `output`, capture
    `channel` (1-16) at a suitable sample rate, measure frequency and duty, compare with the
    requested values, then stop PWM and restore the acquisition settings. Default wiring:
    PWM0 → header pin 2 = CH03."""
    if output not in (0, 1):
        raise ToolError("output must be 0 or 1")
    if not 1 <= freq_hz <= 20_000_000:
        raise ToolError("freq_hz must be 1 … 20 000 000")
    await ensure_ready()
    st = await status()
    old = {k: st["settings"][k] for k in ("sample_rate", "depth", "channels", "trigger", "rle")}
    rates = st.get("rates") or [20_000_000]
    rate = next((r for r in rates if r >= freq_hz * 50 and r >= 20_000_000), rates[-1])
    depth = int(min(max(rate / freq_hz * 40, 200_000), 50_000_000))
    ch0 = ch_ok(channel)
    try:
        await apply_settings({"sample_rate": rate, "depth": depth, "channels": [ch0], "trigger": {}, "rle": False})
        await post("/api/pwm", {"channel": output, "freq": freq_hz, "duty": duty_percent})
        await asyncio.sleep(0.5)
        caps = await captures()
        last = caps[-1]["id"] if caps else 0
        await post("/api/capture")
        meta = await wait_new_capture(last, 30)
        stt = (await get(f"/api/captures/{meta['id']}/stats", ch=str(ch0)))["channels"][str(ch0)]
    finally:
        await post("/api/pwm", {"channel": output, "stop": True})
        await apply_settings(old)
        await settle(old)
    ideal = 200e6 / round(200e6 / freq_hz)          # PWM runs in 5 ns steps
    mf, md = stt.get("frequency_hz"), stt.get("duty_cycle")
    if not stt["edges"] or mf is None:
        return (f"FAIL — no PWM signal on CH{channel:02d} ({stt['edges']} edges). Check the jumper from "
                f"PWM{output} to header pin {channel - 1}.")
    ok = abs(mf - ideal) / ideal < 0.005 and md is not None and abs(md * 100 - duty_percent) < 1.5
    return (f"{'PASS' if ok else 'FAIL'} — PWM{output} → CH{channel:02d} at {fr(rate)}: "
            f"requested {freq_hz:g} Hz / {duty_percent:g} %, measured {mf:,.1f} Hz (ideal {ideal:,.1f}) / "
            f"{(md or 0) * 100:.2f} % over {stt['edges']} edges")


# ---------------------------------------------------------------------------
# tools — analysis
# ---------------------------------------------------------------------------

@mcp.tool()
async def list_captures(limit: int = 20) -> str:
    """List the most recent captures in memory with their time, gap and active channels."""
    caps = (await captures())[-limit:]
    if not caps:
        return "No captures in memory."
    out = []
    for c in caps:
        act = [f"CH{i + 1:02d}({e})" for i, e in enumerate(c["edges"]) if e]
        out.append(f"id {c['id']:>4}  #{c['seq']:<5} {wall(c['t'])}  "
                   + (f"gap {c['gap_ms']:>4.0f} ms  " if c.get("gap_ms") is not None else "             ")
                   + (" ".join(act) if act else "no activity"))
    return "\n".join(out)


@mcp.tool()
async def channel_stats(capture_id: int | None = None, channels: list[int] | None = None) -> str:
    """Detailed statistics per channel for a capture: edges, initial/final level, high
    fraction, first/last edge, min/max pulse, median high/low time, period, frequency,
    duty cycle and whether the signal is periodic."""
    meta = await resolve_capture(capture_id)
    want = chans_or_all(channels)
    st = await get(f"/api/captures/{meta['id']}/stats", ch=",".join(map(str, want)))
    lines = [f"Capture id {meta['id']} at {wall(meta['t'])}"]
    for k, s in st["channels"].items():
        c = int(k)
        lines.append(describe_channel(c, s, rate_of(meta)))
        if s["edges"]:
            detail = {key: (ft(v) if key.endswith("_s") else round(v, 4) if isinstance(v, float) else v)
                      for key, v in s.items() if key not in ("edges",)}
            lines.append(f"    {detail}")
    return "\n".join(lines)


@mcp.tool()
async def decode(protocol: Literal["uart", "spi", "i2c", "can", "onewire", "ws2812", "auto"], capture_id: int | None = None,
                 rx: int | None = None, tx: int | None = None, baud: int = 115200, data_bits: int = 8,
                 parity: Literal["none", "even", "odd"] = "none", stop_bits: float = 1, invert: bool = False,
                 clk: int | None = None, mosi: int | None = None, miso: int | None = None, cs: int | None = None,
                 cpol: int = 0, cpha: int = 0, bits: int = 8,
                 scl: int | None = None, sda: int | None = None,
                 line: int | None = None, bitrate: int = 500_000, sample_point: float = 0.75,
                 overdrive: bool = False, order: str = "GRB",
                 fmt: Literal["ascii", "hex", "dec", "bin"] | None = None, detail: bool = False,
                 all_captures: bool = False, channels: list[int] | None = None) -> str:
    """Decode a protocol. UART: rx and/or tx channel, baud, data_bits, parity, stop_bits,
    invert (idle-low). SPI: clk, mosi, miso, cs (optional), cpol, cpha, bits. I2C: scl, sda.
    CAN (classic 2.0A/B, logic level CAN_RX): line, bitrate, sample_point (0-1) — ID, DLC,
    data, CRC check, ACK. 1-Wire: line, overdrive — RESET/PRESENCE, ROM command, bytes.
    WS2812 / NeoPixel: line, order (GRB, RGB, GRBW …) — #RRGGBB per LED, RESET between frames.
    auto: detect the protocol(s) on `channels` (default: the channels with activity) and decode
    with what was found (see detect_protocols) — the settings are found again for every capture.
    Channels are 1-16. Returns decoded text (UART) or transactions; detail=True lists every
    item with its time. all_captures=True decodes every capture in memory in order."""
    if protocol == "auto":
        dec = None if not channels else {"type": "auto", "name": "Auto", "channels": [ch_ok(c) for c in channels]}
    else:
        dec = decoder_config(protocol, rx, tx, baud, data_bits, parity, stop_bits, invert, clk, mosi, miso,
                             cs, cpol, cpha, bits, scl, sda, fmt, line, bitrate, sample_point, overdrive, order)
    metas = await captures() if all_captures else [await resolve_capture(capture_id)]
    out = []
    for meta in metas:
        if protocol == "auto" and dec is None:
            act = [c for c, e in enumerate(meta.get("edges") or []) if e]
            if not act:
                out.append(f"── capture id {meta['id']} at {wall(meta['t'])}: no activity on any channel")
                continue
            r = await post(f"/api/captures/{meta['id']}/decode",
                           {"decoders": [{"type": "auto", "name": "Auto", "channels": act}]})
        else:
            r = await post(f"/api/captures/{meta['id']}/decode", {"decoders": [dec]})
        ann = r["ann"]
        head = f"── capture id {meta['id']} at {wall(meta['t'])}: {len(ann)} items"
        if not ann:
            out.append(head + " (nothing decoded — check channels / baud / polarity)")
            continue
        errs = sum(1 for a in ann if a["kind"] == "err")
        out.append(head + (f", {errs} errors" if errs else ""))
        if detail:
            for a in ann[:1000]:
                v = a.get("val")
                out.append(f"  {a['s'] / rate_of(meta) * 1e3:10.4f} ms  {a['row']:<10} {a['text']:<8}"
                           + (f" 0x{v:02X}" if v is not None else "") + (f"  ({a['err']})" if a.get("err") else ""))
            if len(ann) > 1000:
                out.append(f"  … {len(ann) - 1000} more")
        elif protocol == "auto":                         # rows "Auto · <found protocol> …"
            byrow: dict[str, list[dict]] = {}
            for a in ann:
                byrow.setdefault(a["row"], []).append(a)
            for row, items in byrow.items():
                data = [a for a in items if a["kind"] == "data"]
                ascii_ = data and sum(len(a["text"]) == 1 for a in data) * 2 >= len(data)   # fmt ascii, not hex
                if " · UART" in row and row.endswith((" RX", " TX")) and ascii_:
                    txt = next(iter(uart_text(items).values()), "")
                    txt = txt if len(txt) <= 3000 else txt[:3000] + f" … ({len(txt) - 3000} more chars)"
                    out.append(f"  {row}:")
                    out += ["    " + l for l in txt.rstrip("\n").split("\n")]
                else:
                    txt = " ".join(a["text"] for a in items)
                    out.append(f"  {row}: {txt[:4000]}" + (" …" if len(txt) > 4000 else ""))
        elif protocol == "uart" and (fmt or "ascii") == "ascii":
            for row, text in uart_text(ann).items():
                out.append(f"  {row} (first byte at {ann[0]['s'] / rate_of(meta) * 1e3:.3f} ms):")
                if len(text) > 3000:
                    text = text[:3000] + f" … ({len(text) - 3000} more chars)"
                out += ["    " + l for l in text.rstrip("\n").split("\n")]
            if errs > len(ann) / 2:
                out.append("  ⚠ most bytes have framing/parity errors — wrong baud rate, polarity, "
                           "or a noisy line (check the ground connection)")
        elif protocol in ("can", "onewire", "ws2812"):   # one line per frame / reset
            frames, cur = [], []
            for a in ann:
                t = a["text"]
                if t in ("SOF", "RESET") and protocol != "ws2812" and cur:
                    frames.append(cur); cur = []
                if t not in ("SOF", "EOF"):
                    cur.append((a["s"], t + (f" ({a['err']})" if a.get("err") else "")))
                if t == "RESET" and protocol == "ws2812":
                    frames.append(cur); cur = []
            frames += [cur] if cur else []
            for f in frames[:200]:
                txt = " ".join(t for _, t in f)
                out.append(f"  {f[0][0] / rate_of(meta) * 1e3:10.4f} ms  {txt[:1000]}" + (" …" if len(txt) > 1000 else ""))
            if len(frames) > 200:
                out.append(f"  … {len(frames) - 200} more frames")
        else:
            byrow: dict[str, list[str]] = {}
            for a in ann:
                byrow.setdefault(a["row"], []).append(a["text"])
            for row, items in byrow.items():
                txt = " ".join(items)
                out.append(f"  {row}: {txt[:4000]}" + (" …" if len(txt) > 4000 else ""))
    return "\n".join(out)


# argument names of decode() for the roles of the own decoders
_DECODE_ARGS = {"uart": {"rx": "rx", "tx": "tx"}, "spi": {"clk": "clk", "mosi": "mosi", "miso": "miso", "cs": "cs"},
                "i2c": {"scl": "scl", "sda": "sda"}, "can": {"rx": "line"}, "onewire": {"data": "line"},
                "ws2812": {"data": "line"}}
_DECODE_PARAMS = {"uart": ("baud", "data_bits", "parity", "stop_bits", "invert"), "spi": ("cpol", "cpha", "bits"),
                  "can": ("bitrate", "sample_point"), "onewire": ("overdrive",), "ws2812": ("order",)}


def decoder_call(dec: dict | None) -> str | None:
    """The decode() / sigrok_decode() call (1-based channels) that runs a detected decoder."""
    if not dec:
        return None
    t = dec.get("type")
    chans = {k: int(v) + 1 for k, v in (dec.get("ch") or {}).items() if v not in (None, "", -1)}
    if t in _DECODE_ARGS:
        args = [f'protocol="{t}"'] + [f"{_DECODE_ARGS[t][k]}={v}" for k, v in chans.items() if k in _DECODE_ARGS[t]]
        args += [f"{k}={dec[k]!r}" for k in _DECODE_PARAMS.get(t, ()) if k in dec]
        return f"decode({', '.join(args)})"
    if t == "sigrok":
        ids = dec.get("ids") or []
        ids = [v for _, v in sorted(ids.items(), key=lambda kv: int(kv[0]))] if isinstance(ids, dict) else list(ids)
        opts = {k: str(v) for k, v in (dec.get("options") or {}).items()}
        return (f"sigrok_decode(decoders={json.dumps([i for i in ids if i])}, channels={json.dumps(chans)}"
                + (f", options={json.dumps(opts)}" if opts else "") + ")")
    return None


def candidate_text(c: dict, indent: str = "  ") -> list[str]:
    roles = ", ".join(f"{k} CH{int(v) + 1:02d}" for k, v in (c.get("channels") or {}).items())
    lines = [f"{indent}{c.get('label') or c.get('protocol')} — {roles} — confidence {c.get('confidence', 0) * 100:.0f} %"]
    if c.get("evidence"):
        lines.append(f"{indent}    evidence: {c['evidence']}")
    if c.get("preview"):
        lines.append(f"{indent}    preview: {c['preview']!r}")
    return lines


@mcp.tool()
async def detect_protocols(channels: list[int] | None = None, capture_id: int | None = None,
                           start_ms: float = 0, end_ms: float | None = None, buses: bool = True) -> str:
    """Find out which protocol is on which channel, with its settings, without knowing them:
    single pins (UART baud/format/polarity, LIN, DMX512, MIDI, CAN bitrate, 1-Wire, WS2812, IR
    NEC/RC5/SIRC, DHT11/AM230x, USB PD, PWM/clock) and, with several channels, buses and the
    role of each line (I²C, SPI with CPOL/CPHA, I²S, SWD, JTAG, MDIO, PS/2, Wiegand, UART pairs).
    channels: 1-16 (default: every channel with activity); start_ms/end_ms limit the window.
    Results are verified by decoding; for each one the matching decode() / sigrok_decode() call
    is printed. decode(protocol="auto", channels=[…]) detects and decodes in one step. In the web
    UI the same is "Detect protocols…" (Decoders panel) or an Auto-detect decoder."""
    meta = await resolve_capture(capture_id)
    rate = rate_of(meta)
    body: dict = {"buses": buses, "start": int(start_ms * rate / 1e3)}
    if channels:
        body["channels"] = [ch_ok(c) for c in channels]
    if end_ms is not None:
        body["end"] = int(end_ms * rate / 1e3)
    r = await post(f"/api/captures/{meta['id']}/autodetect", body)
    chn = lambda cs: ", ".join(f"CH{int(c) + 1:02d}" for c in cs)
    analysed = r.get("analysed") or []
    if not analysed:
        return f"Capture id {meta['id']}: no channel with activity — nothing to detect."
    out = [f"Capture id {meta['id']} at {wall(meta['t'])} — analysed {chn(analysed)} in {r.get('ms', 0):.0f} ms"]
    best = r.get("best") or []
    if best:
        out.append("Found:")
        for c in best:
            out += candidate_text(c)
            call = decoder_call(c.get("decoder"))
            if call:
                out.append(f"      → {call}")
            if c.get("decoder"):
                out.append(f"      web-UI decoder config (0-based channels): {json.dumps(c['decoder'])}")
    else:
        out.append("No protocol recognised.")
    used = {(c.get("protocol"), json.dumps(c.get("channels"), sort_keys=True)) for c in best}
    alts = []
    for k, cands in sorted((r.get("channels") or {}).items(), key=lambda kv: int(kv[0])):
        rest = [c for c in cands if (c.get("protocol"), json.dumps(c.get("channels"), sort_keys=True)) not in used]
        if rest:
            alts.append(f"  CH{int(k) + 1:02d}: " + "; ".join(
                f"{c.get('label')} ({c.get('confidence', 0) * 100:.0f} %)" for c in rest[:4]))
    brest = [c for c in r.get("buses") or [] if (c.get("protocol"), json.dumps(c.get("channels"), sort_keys=True)) not in used]
    if alts or brest:
        out.append("Alternatives:")
        out += alts
        for c in brest[:6]:
            out += candidate_text(c)
    claimed = {int(v) for c in best for v in (c.get("channels") or {}).values()}
    idle = [c for c in r.get("idle") or [] if int(c) not in claimed]
    if idle:
        out.append(f"Idle / too little activity: {chn(idle)}")
    return "\n".join(out)


@mcp.tool()
async def uart_monitor(channel: int, baud: int = 115200, duration_s: float = 5, invert: bool = False,
                       data_bits: int = 8, parity: Literal["none", "even", "odd"] = "none") -> str:
    """Watch a UART line over time: captures continuously for duration_s (max 120) and
    returns the decoded lines with wall-clock timestamps, like a serial monitor. Note that
    ~25 % of the time falls into gaps between captures, so some lines may be missing."""
    await ensure_ready()
    duration_s = max(0.5, min(120.0, duration_s))
    dec = decoder_config("uart", channel, None, baud, data_bits, parity, 1, invert, None, None, None, None,
                         0, 0, 8, None, None, "ascii")
    caps = await captures()
    last = caps[-1]["id"] if caps else 0
    st = await status()
    was_running = st["continuous"]
    old = {k: st["settings"][k] for k in ("keep", "keep_channels", "stop_after", "stop_on_activity",
                                          *no_interval(st["settings"]))}
    if not was_running:
        # don't inherit a stop_after / trigger / interval left over from an earlier start_continuous()
        await apply_settings({"keep": "all", "keep_channels": [], "stop_after": 0, "stop_on_activity": False,
                              **no_interval(st["settings"])})
        await post("/api/start")
    lines, partial, n = [], "", 0
    end = time.monotonic() + duration_s
    try:
        while time.monotonic() < end:
            new = [c for c in await captures() if c["id"] > last]
            for meta in new:
                last = meta["id"]
                n += 1
                ann = (await post(f"/api/captures/{meta['id']}/decode", {"decoders": [dec]}))["ann"]
                if meta.get("gap_ms") and partial:
                    partial += " ⋯"
                t_line = None
                for a in ann:
                    v = a.get("val")
                    if t_line is None:
                        t_line = meta["t"] + a["s"] / rate_of(meta)
                    if v == 10:
                        lines.append(f"{wall(t_line)}  {partial}")
                        partial, t_line = "", None
                    elif v != 13:
                        partial += a["text"] if len(a["text"]) == 1 else f"<{a['text']}>"
                        if len(partial) > 240:
                            lines.append(f"{wall(t_line)}  {partial} ↩")
                            partial, t_line = "", None
            await asyncio.sleep(0.2)
    finally:
        if not was_running:
            await post("/api/stop")
            await apply_settings(old)
            await settle(old)
    if partial:
        lines.append(f"(unterminated) {partial}")
    head = f"UART CH{channel:02d} @ {baud} baud for {duration_s:.1f} s — {n} captures, {len(lines)} lines"
    return head + ("\n" + "\n".join(lines[-500:]) if lines else "\n(no data — check channel, baud and polarity)")


@mcp.tool()
async def read_waveform(capture_id: int | None = None, channels: list[int] | None = None,
                        start_ms: float | None = None, end_ms: float | None = None, width: int = 100) -> str:
    """Render channels as a text waveform so you can see their shape. Legend: '‾' high,
    '_' low, '|' one transition in that column, '#' several transitions. Without start/end
    it zooms to the region with activity. width = characters (20-300)."""
    meta = await resolve_capture(capture_id)
    width = max(20, min(300, width))
    want = chans_or_all(channels)
    if start_ms is None or end_ms is None:
        st = await get(f"/api/captures/{meta['id']}/stats", ch=",".join(map(str, want)))
        firsts = [s["first_edge_s"] for s in st["channels"].values() if s["edges"]]
        lasts = [s["last_edge_s"] for s in st["channels"].values() if s["edges"]]
        if firsts:
            a, b = min(firsts), max(lasts)
            pad = max((b - a) * 0.04, 20e-6)
            start_ms = (a - pad) * 1e3 if start_ms is None else start_ms
            end_ms = (b + pad) * 1e3 if end_ms is None else end_ms
        else:
            start_ms, end_ms = start_ms or 0.0, end_ms or meta["dur"] * 1e3
    s0 = max(0, int(start_ms * rate_of(meta) / 1e3))
    s1 = min(meta["n"], int(end_ms * rate_of(meta) / 1e3))
    if s1 <= s0:
        raise ToolError("end_ms must be after start_ms")
    w = await get(f"/api/captures/{meta['id']}/wave", start=s0, end=s1, px=width, ch=",".join(map(str, want)))
    col = (s1 - s0) / width
    out = [f"Capture id {meta['id']}  {ft(s0 / rate_of(meta))} → {ft(s1 / rate_of(meta))}  ({ft(col / rate_of(meta))} per character)"]
    for c in want:
        d = w["ch"][str(c)]
        if "b" in d:
            row = "".join({"0": "_", "1": "‾", "2": "#"}[x] for x in d["b"][:width])
        else:
            cnt = [0] * width
            for e in d["e"]:
                k = int((e - s0) / col)
                if 0 <= k < width:
                    cnt[k] += 1
            lvl, row = d["l0"], ""
            for k in range(width):
                if cnt[k] == 0:
                    row += "‾" if lvl else "_"
                else:
                    row += "|" if cnt[k] == 1 else "#"
                    lvl ^= cnt[k] & 1
        out.append(f"CH{c + 1:02d} {row}")
    ruler = [" "] * width
    for frac in (0, 0.5, 1):
        lab = ft((s0 + (s1 - s0) * frac) / rate_of(meta))
        pos = min(width - len(lab), int(frac * (width - 1)))
        ruler[pos:pos + len(lab)] = lab
    out.append("     " + "".join(ruler))
    return "\n".join(out)


@mcp.tool()
async def get_edges(channel: int, capture_id: int | None = None, start_ms: float = 0,
                    end_ms: float | None = None, limit: int = 200) -> str:
    """Exact transition times of one channel within a window (times in µs from capture
    start, and the level after each edge). Use for precise timing analysis."""
    meta = await resolve_capture(capture_id)
    if end_ms is None:
        end_ms = meta["dur"] * 1e3
    r = await get(f"/api/captures/{meta['id']}/edges", ch=ch_ok(channel), start=int(start_ms * rate_of(meta) / 1e3),
                  end=int(end_ms * rate_of(meta) / 1e3), limit=max(1, min(5000, limit)))
    lines = [f"CH{channel:02d}, capture id {meta['id']}, {start_ms} → {end_ms} ms: level at start "
             f"{'HIGH' if r['level_at_start'] else 'LOW'}, {r['total_in_range']} edges"
             + (f" (showing first {len(r['edges'])})" if r["truncated"] else "")]
    prev = None
    for e, lv in zip(r["edges"], r["levels_after"]):
        dt = f"  (+{ft((e - prev) / rate_of(meta))})" if prev is not None else ""
        lines.append(f"  {e / rate_of(meta) * 1e6:12.2f} µs  → {'HIGH' if lv else 'LOW '}{dt}")
        prev = e
    return "\n".join(lines)


@mcp.tool()
async def measure(channel: int, time_ms: float, capture_id: int | None = None) -> str:
    """Measure one channel around a point in time: current level, width of the pulse under
    that point, period, frequency and duty cycle."""
    meta = await resolve_capture(capture_id)
    m = await get(f"/api/captures/{meta['id']}/measure", ch=ch_ok(channel), t=int(time_ms * rate_of(meta) / 1e3))
    parts = [f"CH{channel:02d} at {time_ms} ms: {'HIGH' if m['level'] else 'LOW'}"]
    if m.get("width"):
        parts.append(f"pulse {ft(m['width'] / rate_of(meta))}")
    if m.get("period"):
        parts.append(f"period {ft(m['period'] / rate_of(meta))} ({ff(rate_of(meta) / m['period'])})")
    if m.get("duty") is not None:
        parts.append(f"duty {m['duty'] * 100:.1f} %")
    if m.get("prev") is None and m.get("next") is None:
        parts.append("no edges in this capture")
    return " · ".join(parts)


# ---------------------------------------------------------------------------
# tools — files
# ---------------------------------------------------------------------------

@mcp.tool()
async def export_capture(path: str, fmt: Literal["sr", "vcd", "csv", "bin", "atkdl", "samples"] = "sr", capture_id: int | None = None,
                         all_captures: bool = False, uart_channel: int | None = None, uart_baud: int = 115200) -> str:
    """Save a capture to a file: 'sr' (sigrok/PulseView), 'vcd', 'csv' (decoded data —
    give uart_channel/uart_baud) or 'bin' (raw samples: one little-endian uint16 per sample,
    bit n = CH n+1, no header — numpy.fromfile(path, '<u2')) or 'atkdl' (session file the
    vendor software ATK-Logic opens; one capture) or 'samples' (CSV with one row per change of any
    channel, ATK-Logic's layout). all_captures=True exports every
    capture in memory (.vcd keeps real timing and gaps; .sr/.bin concatenate the samples).
    Relative paths are relative to the repository's data/exports/ folder."""
    if not os.path.isabs(path):
        path = os.path.join(ROOT, "data", "exports", path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ids = "all" if all_captures else [(await resolve_capture(capture_id))["id"]]
    decs = []
    if fmt == "csv":
        if uart_channel is None:
            raise ToolError("csv export needs uart_channel (decoded data)")
        decs = [decoder_config("uart", uart_channel, None, uart_baud, 8, "none", 1, False,
                               None, None, None, None, 0, 0, 8, None, None, "ascii")]
    data = await post_raw("/api/export", {"fmt": fmt, "ids": ids, "decoders": decs})
    with open(path, "wb") as f:
        f.write(data)
    if fmt == "bin":
        rate = rate_of(await resolve_capture(None if all_captures else capture_id))
        return (f"Wrote {len(data):,} bytes ({len(data) // 2:,} samples at {fr(rate)}, uint16 little-endian, "
                f"bit n = CH n+1) to {path}")
    return f"Wrote {len(data):,} bytes to {path}"


@mcp.tool()
async def recording(on: bool) -> str:
    """Start or stop saving every new capture to disk (data/recordings/<date-time>/)."""
    await post("/api/record", {"on": on})
    for _ in range(40):
        st = await status()
        if bool(st["recording"]) == bool(on):
            break
        await asyncio.sleep(0.1)
    return f"Recording {'ON → ' + st['recording'] if st['recording'] else 'off'}"


@mcp.tool()
async def list_recordings() -> str:
    """List saved recording sessions."""
    recs = await get("/api/recordings")
    if not recs:
        return "No recordings."
    return "\n".join(f"{r['name']}  {r['captures']} captures  {r['bytes'] / 1024:.0f} KB" for r in recs)


@mcp.tool()
async def load_recording(name: str) -> str:
    """Load a saved recording into memory (replaces the captures in memory) so it can be
    analysed with the other tools."""
    r = await post("/api/recordings/load", {"name": name})
    return f"Loaded {name}: {r['captures']} captures.\n" + await list_captures(10)


@mcp.tool()
async def import_atkdl(path: str) -> str:
    """Open an ATK-Logic session file (.atkdl) as a new capture and decode it with the decoders
    stored in the file (UART, I²C, SPI, CAN, WS2812 are supported). Relative paths are relative
    to the repository (vendor examples: data/vendor_samples/)."""
    full = path if os.path.isabs(path) else os.path.join(ROOT, path)
    if not os.path.isfile(full):
        raise ToolError(f"no such file: {full}")
    with open(full, "rb") as f:
        r = await request("POST", "/api/import", params={"name": os.path.basename(full)}, data=f.read())
    meta = await resolve_capture(r["id"])
    out = [f"Opened {os.path.basename(full)} as capture id {r['id']}: {ft(r['samples'] / r['rate'])} at {fr(r['rate'])}"
           + (f", trigger at {ft(r['trigger'] / r['rate'])}" if r.get("trigger") is not None else "")]
    for d in r["decoders"]:
        ann = (await post(f"/api/captures/{r['id']}/decode", {"decoders": [d]}))["ann"]
        good = [a for a in ann if a["kind"] == "data"]
        errs = sum(a["kind"] == "err" for a in ann)
        sample = " ".join(a["text"] for a in good[:24])
        out.append(f"{d['name']} ({d['type']}): {len(good)} values, {errs} errors — {sample}")
    if not r["decoders"]:
        out.append("The file has no decoder that this tool supports.")
    return "\n".join(out) + "\n" + await capture_summary(meta)


@mcp.tool()
async def copy_channel(from_capture_id: int, from_channel: int, to_channel: int,
                       to_capture_id: int | None = None, align: Literal["start", "trigger"] = "start") -> str:
    """Copy a channel (1-16) of one capture into a channel of another (default: the newest) with
    the same sample rate — e.g. combine an opened .atkdl file with a live capture. align
    "trigger" lines up the files' trigger points (known for imported .atkdl files)."""
    src = await resolve_capture(from_capture_id)
    dst = await resolve_capture(to_capture_id)
    body = {"from_capture": src["id"], "from_ch": ch_ok(from_channel), "to_ch": ch_ok(to_channel), "align": align}
    if align == "trigger":
        if src.get("trigger") is None or dst.get("trigger") is None:
            raise ToolError("align='trigger' needs both captures to have a known trigger point")
        body.update(from_trigger=src["trigger"], to_trigger=dst["trigger"])
    r = await post(f"/api/captures/{dst['id']}/copy_channel", body)
    return (f"Capture {dst['id']} CH{to_channel:02d} ← capture {src['id']} CH{from_channel:02d} "
            f"({r['edges']} edges)\n" + await capture_summary(await resolve_capture(dst["id"]), [to_channel]))


@mcp.tool()
async def list_sigrok_decoders(search: str | None = None, kind: Literal["all", "base", "upper", "custom"] = "all",
                               reload: bool = False) -> str:
    """The protocol library usable with sigrok_decode(): 200+ decoders — every protocol of
    ATK-Logic's "Base Protocol" and "Upper Layer Protocol" lists, the libsigrokdecode set, and
    custom decoders from the repo's decoders/ folder (docs/custom-decoders.md).
    Base protocols read channels; upper-layer ones stack on others (shown "on i2c" etc. — give
    sigrok_decode just their id, the lower layers are added). search filters by id, name,
    description or tag; kind = all | base | upper | custom; reload=True rereads the folders
    (after adding or editing a custom decoder)."""
    r = await (post("/api/sigrok/reload") if reload else get("/api/sigrok/decoders"))
    if not r["available"]:
        return ("No protocol decoders found — install libsigrokdecode (e.g. with PulseView) or ATK-Logic, "
                f"or add your own to {r.get('custom_dir', 'decoders/')}.")
    q = (search or "").lower()
    groups = {"base": [], "upper": [], "custom": []}
    for d in r["decoders"]:
        if q and q not in f"{d['id']} {d['name']} {d['longname']} {d.get('desc', '')} {' '.join(d.get('tags', []))}".lower():
            continue
        g = "custom" if d.get("origin") == "custom" else d.get("kind", "base")
        if kind != "all" and g != kind and not (kind in ("base", "upper") and d.get("kind") == kind):
            continue
        chain = d.get("chain") or []
        on = f" [on {' → '.join(chain[:-1])}]" if d.get("kind") == "upper" and len(chain) > 1 else \
            (" [no producer of " + "/".join(d["inputs"]) + "]" if d.get("kind") == "upper" else "")
        chans = d["channels"] if d.get("kind") == "base" else []
        opts = ", ".join(f"{k}={v}" for k, v in d["options"].items())
        groups[g].append(f"{d['id']} — {d['longname'] or d['name']}{on}"
                         + (f"; channels: {', '.join(chans)}" if chans else "")
                         + (f" (optional: {', '.join(d['optional_channels'])})" if d.get("kind") == "base" and d["optional_channels"] else "")
                         + (f"; options: {opts}" if opts else "")
                         + (f"; NEEDS {d['needs']}" if d.get("needs") else ""))
    out = []
    for g, title in (("base", "Base protocols"), ("upper", "Upper-layer protocols"), ("custom", "Custom decoders")):
        if groups[g]:
            out.append(f"{title} ({len(groups[g])}):")
            out += ["  " + x for x in groups[g]]
    if not out:
        return f"no decoder matches {search!r}"
    out.append(f"(custom decoder folder: {r.get('custom_dir')})")
    return "\n".join(out)


@mcp.tool()
async def sigrok_decode(decoders: list[str], channels: dict[str, int], options: dict[str, str] | None = None,
                        capture_id: int | None = None, start_ms: float = 0, end_ms: float | None = None,
                        show_bits: bool = False, limit: int = 80) -> str:
    """Decode with the protocol library (see list_sigrok_decoders). decoders: one id or a stack;
    an upper-layer id alone gets its lower layers added, e.g. ["eeprom24xx"] = ["i2c",
    "eeprom24xx"], ["modbus"] = ["uart", "modbus"], ["ds18b20"] = ["onewire_link",
    "onewire_network", "ds18b20"]. channels: the base decoder's channel id → channel 1-16, e.g.
    {"scl": 8, "sda": 7}; options: options of any layer, e.g. {"baudrate": "9600"}.
    start_ms/end_ms limit the range — the decoders run at about 650 k edges/s."""
    if not decoders:
        raise ToolError("give at least one decoder id")
    meta = await resolve_capture(capture_id)
    rate = rate_of(meta)
    ch = {k: ch_ok(v) for k, v in channels.items()}
    dec = {"type": "sigrok", "name": "→".join(decoders), "ids": decoders, "ch": ch, "options": options or {},
           "bits": show_bits, "start": int(start_ms * rate / 1e3)}
    if end_ms is not None:
        dec["end"] = int(end_ms * rate / 1e3)
    ann = (await post(f"/api/captures/{meta['id']}/decode", {"decoders": [dec]}))["ann"]
    if not ann:
        return "No annotations — check the channels, options and range."
    rows = {}
    for a in ann:
        rows.setdefault(a["row"], []).append(a)
    out = [f"{len(ann)} annotations in capture id {meta['id']}"]
    for row, items in rows.items():
        out.append(f"{row} ({len(items)}):")
        for a in items[:limit]:
            out.append(f"  {a['s'] / rate * 1e3:10.4f} ms  {a['text']}" + (" [error]" if a["kind"] == "err" else ""))
        if len(items) > limit:
            out.append(f"  … {len(items) - limit} more")
    return "\n".join(out)


CUSTOM_DIR = os.environ.get("ATK_DECODERS") or os.path.join(ROOT, "decoders")


@mcp.tool()
async def read_decoder_source(decoder_id: str) -> str:
    """The Python source (pd.py, __init__.py, helper files) of any decoder in the protocol
    library — to learn the format from a similar protocol before writing one with
    create_custom_decoder (e.g. "uart", "i2c", "spi", "onewire_link"), or to edit a custom one.
    Stacked decoders show in their docstring / decode() what their lower layer sends."""
    r = await request("GET", "/api/sigrok/source", params={"id": decoder_id})
    out = [f"# {decoder_id} — {r['origin']} decoder in {r['path']}"]
    for name, text in r["files"].items():
        out += [f"\n# ===== {name} =====", text]
    return "\n".join(out)


@mcp.tool()
async def create_custom_decoder(decoder_id: str, pd_py: str, description: str = "", overwrite: bool = False,
                                test_channels: dict[str, int] | None = None, test_options: dict | None = None,
                                capture_id: int | None = None, start_ms: float = 0,
                                end_ms: float | None = None) -> str:
    """Write a custom protocol decoder (libsigrokdecode format, API 3) into the repo's decoders/
    folder, load it into the protocol library and optionally test it on a capture. It is then
    available everywhere: web UI (Protocol library → Custom), sigrok_decode(), the decoded-match
    keep filter.

    decoder_id: lowercase id ([a-z][a-z0-9_]*), also the folder name; must equal `id = '…'` in pd_py.
    pd_py: the whole pd.py. Minimal shape (full guide: resource atk://docs/custom-decoders;
    examples: read_decoder_source("pulse_width") / ("text_lines") / ("uart")):

        import sigrokdecode as srd
        class Decoder(srd.Decoder):
            api_version = 3
            id = 'my_proto'; name = 'My proto'; longname = 'My protocol'; desc = 'One line.'
            license = 'mit'; inputs = ['logic']; outputs = []; tags = ['Embedded/industrial']
            channels = ({'id': 'data', 'name': 'DATA', 'desc': 'Data line'},)
            options = ({'id': 'bitrate', 'desc': 'Bit rate', 'default': 9600},)
            annotations = (('bit', 'Bit'), ('byte', 'Byte'), ('warning', 'Warning'))
            annotation_rows = (('bits', 'Bits', (0,)), ('bytes', 'Bytes', (1, 2)))
            def __init__(self): self.samplerate = None
            def metadata(self, key, value):
                if key == srd.SRD_CONF_SAMPLERATE: self.samplerate = value
            def start(self): self.out_ann = self.register(srd.OUTPUT_ANN)
            def decode(self):
                while True:
                    (data,) = self.wait({0: 'f'})      # 'r' 'f' 'e' edges, 'h' 'l' levels, {'skip': n}
                    ss = self.samplenum                 # sample index of the match
                    ...
                    self.put(ss, es, self.out_ann, [1, ['Byte 0x%02X' % v, '%02X' % v]])

    Upper-layer decoders: inputs = ['uart'] (or 'i2c', 'spi', …) and decode(self, ss, es, data)
    receives the lower decoder's OUTPUT_PYTHON items (see that decoder's source). An exception
    keeps the annotations made so far and adds "decoder stopped: …"; print() output is dropped.

    test_channels: the decoder's channel ids → channel 1-16 (for an upper-layer decoder: the base
    decoder's channels, e.g. {"rx": 2}); test_options: its options; capture_id / start_ms / end_ms:
    which capture and range (default: the newest, all). overwrite=True replaces an existing custom
    decoder of that id (never one of the installed ones). The web app must run on this machine
    (it reads the same decoders/ folder)."""
    import re as _re
    if not _re.fullmatch(r"[a-z][a-z0-9_]{0,40}", decoder_id):
        raise ToolError("decoder_id: lowercase letters, digits and _ (start with a letter)")
    m = _re.search(r"^\s*id\s*=\s*['\"]([^'\"]+)['\"]", pd_py, _re.M)
    if not m or m.group(1) != decoder_id:
        found = repr(m.group(1)) if m else "none"
        raise ToolError(f"pd_py must define id = '{decoder_id}' in class Decoder (found {found})")
    if not _re.search(r"^class\s+Decoder\s*\(", pd_py, _re.M):
        raise ToolError("pd_py must define class Decoder(srd.Decoder)")
    try:
        compile(pd_py, f"{decoder_id}/pd.py", "exec")
    except SyntaxError as e:
        raise ToolError(f"syntax error in pd.py line {e.lineno}: {e.msg}")
    folder = os.path.join(CUSTOM_DIR, decoder_id)
    lib = await get("/api/sigrok/decoders")
    other = next((d for d in lib.get("decoders", []) if d["id"] == decoder_id and d.get("origin") != "custom"), None)
    if other:
        raise ToolError(f"{decoder_id!r} is an installed {other['origin']} decoder — choose another id")
    if os.path.exists(folder) and not overwrite:
        raise ToolError(f"custom decoder {decoder_id!r} exists — overwrite=True to replace it "
                        f"(read_decoder_source shows the current code)")
    os.makedirs(folder, exist_ok=True)
    doc = (description or f"Custom decoder {decoder_id}.").replace('"""', "'")
    with open(os.path.join(folder, "__init__.py"), "w") as f:
        f.write("##\n## Custom decoder (created with the ATK MCP tool create_custom_decoder)\n##\n\n"
                f'"""\n{doc}\n"""\n\nfrom .pd import Decoder\n')
    with open(os.path.join(folder, "pd.py"), "w") as f:
        f.write(pd_py if pd_py.endswith("\n") else pd_py + "\n")
    r = await post("/api/sigrok/reload")
    if decoder_id in (r.get("broken") or {}):
        return (f"Wrote {folder}, but it does not load: {r['broken'][decoder_id]}\n"
                "Fix pd_py and call again with overwrite=True.")
    info = next((d for d in r.get("decoders", []) if d["id"] == decoder_id), None)
    if info is None:
        return f"Wrote {folder}, but the protocol library does not list {decoder_id!r} (is the web app on this machine?)."
    base = info
    if info["kind"] == "upper" and info.get("chain"):
        base = next((d for d in r["decoders"] if d["id"] == info["chain"][0]), info)
    lines = [f"Custom decoder {decoder_id!r} written to {folder} and loaded: {info['kind']} decoder"
             + (f" on {' → '.join(info['chain'][:-1])}" if info["kind"] == "upper" and info.get("chain") else "")
             + f"; channels {', '.join(base['channels']) or '—'}"
             + (f" (optional: {', '.join(base['optional_channels'])})" if base["optional_channels"] else "")
             + (f"; options {info['options']}" if info["options"] else "")]
    if test_channels:
        try:
            lines.append(await sigrok_decode([decoder_id], test_channels, test_options, capture_id,
                                             start_ms, end_ms, False, 15))
        except ToolError as e:
            lines.append(f"Test decode failed: {e}")
    return "\n".join(lines)


@mcp.tool()
async def delete_custom_decoder(decoder_id: str) -> str:
    """Delete a custom decoder from the repo's decoders/ folder (installed decoders are never
    touched) and reload the protocol library."""
    import shutil
    folder = os.path.realpath(os.path.join(CUSTOM_DIR, decoder_id))
    if os.path.dirname(folder) != os.path.realpath(CUSTOM_DIR) or not os.path.isfile(os.path.join(folder, "pd.py")):
        raise ToolError(f"no custom decoder {decoder_id!r} in {CUSTOM_DIR}")
    shutil.rmtree(folder)
    await post("/api/sigrok/reload")
    return f"Deleted custom decoder {decoder_id!r} ({folder})."


@mcp.tool()
async def clear_captures() -> str:
    """Delete all captures from memory (recordings on disk are kept)."""
    await request("DELETE", "/api/captures")
    return "Captures cleared."


# ---------------------------------------------------------------------------
# resources
# ---------------------------------------------------------------------------

def _doc(name: str) -> str:
    """A file from docs/ (in a pip install without the docs: a pointer to them)."""
    for base in (ROOT, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))):
        p = os.path.join(base, "docs", name)
        if os.path.isfile(p):
            return open(p, encoding="utf-8").read()
    return f"docs/{name} is not installed here — https://github.com/MichaelMIL/alientek-dl16/blob/main/docs/{name}"


@mcp.resource("atk://docs/protocol", name="protocol", mime_type="text/markdown",
              description="USB protocol reference of the ATK DL16 Plus")
def protocol_doc() -> str:
    return _doc("protocol.md")


@mcp.resource("atk://docs/custom-decoders", name="custom-decoders", mime_type="text/markdown",
              description="How to write a custom protocol decoder (libsigrokdecode format) for create_custom_decoder")
def custom_decoders_doc() -> str:
    return _doc("custom-decoders.md")


@mcp.resource("atk://docs/hardware", name="hardware", mime_type="text/markdown",
              description="Analyzer specs, pinout and the test-signal setup")
def hardware_doc() -> str:
    return _doc("hardware.md")


def main():
    """Entry point (atk-mcp / python3 -m mcp_server): the MCP server on stdio."""
    mcp.run("stdio")


if __name__ == "__main__":
    main()
