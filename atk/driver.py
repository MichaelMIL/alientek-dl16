"""
atk.driver — userspace driver for the ATK DL16 Plus logic analyzer (1a86:ffcc).

All USB I/O goes through one libusb1 (usb1) handle:
  * commands / short responses: synchronous bulk transfers
  * capture stream: N queued async 16KB IN transfers (the device aborts the capture
    if the host leaves gaps between reads)

Protocol summary: see CLAUDE.md / boot_sequence.md. Command payloads come from atk.protocol
(verbatim from ATK USB captures).

    with ATK() as dev:
        dev.init()                 # boot (launches+kills ATK only if the FPGA needs it)
        cap = dev.capture()        # one 10M-sample, 20 MS/s capture → Capture
        cap = dev.capture()        # re-arms automatically
"""
from __future__ import annotations

import os, signal, subprocess, threading, time
from dataclasses import dataclass, field

import numpy as np
import usb1

from atk import protocol as P  # command payloads + constants

VID, PID = P.VENDOR_ID, P.PRODUCT_ID
EP_OUT, EP_IN = P.EP_OUT, P.EP_IN
XFER = 16384
FRAME, SECTOR, NCH = 2048, 512, 16
SAMPLE_RATE = 20_000_000
DEPTH = 10_000_000             # default samples per channel (500 ms at 20 MS/s)
FRAME_PAYLOAD = 2032          # sample bytes per data frame


def data_frames(depth: int, nch: int = NCH) -> int:
    """Data frames the device sends for a capture: one frame per channel in rotation,
    each carrying 2032 sample bytes (16 × ceil(depth/8 / 2032))."""
    sample_bytes = -(-depth // 8)                  # ceil(depth / 8)
    return nch * -(-sample_bytes // FRAME_PAYLOAD)  # × ceil(bytes / 2032), per enabled channel


DATA_FRAMES = data_frames(DEPTH)   # 9856 for the default depth

ATK_BIN = "/opt/apps/atk-logic/ATK-Logic"
ATK_LIBS = "/opt/apps/atk-logic/lib"
ATK_MARKER = "设备连接成功"


class ATKError(RuntimeError):
    pass


def log(msg: str):
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# Stream parsing
# ---------------------------------------------------------------------------

def frames_words(raw: bytes) -> np.ndarray:
    """(nframes, 2048) uint8, de-interleaved (16-bit words round-robin over 4 sectors)."""
    n = len(raw) // FRAME
    fr = np.frombuffer(raw[:n * FRAME], dtype=np.uint8).reshape(n, 4, SECTOR // 2, 2)
    return fr.transpose(0, 2, 1, 3).reshape(n, FRAME)


def frame_type(raw_frame: bytes) -> int:
    return raw_frame[0] | raw_frame[1] << 8


def channel_payloads(raw: bytes) -> list[list[np.ndarray]]:
    """Payload pieces of the data frames, per channel."""
    w = frames_words(raw)
    typ = w[:, 0].astype(np.uint16) | (w[:, 1].astype(np.uint16) << 8)
    ln = w[:, 2].astype(np.uint16) | (w[:, 3].astype(np.uint16) << 8)
    ch = w[:, 4].astype(np.uint16) | (w[:, 5].astype(np.uint16) << 8)
    parts: list[list[np.ndarray]] = [[] for _ in range(NCH)]
    for i in np.nonzero(typ == 0x010A)[0]:
        c = int(ch[i])
        if c < NCH:
            parts[c].append(w[i, 6:6 + int(ln[i]) - 2])   # drop `00 0b` trailer
    return parts


def split_rle(raw: bytes) -> list[tuple[np.ndarray, np.ndarray]]:
    """RLE capture → per channel (counts, values): `value` (8 samples, LSB first) repeated
    `count` times. Stream = [count u8][value u8] pairs; count 0 is padding."""
    out = []
    for p in channel_payloads(raw):
        a = np.concatenate(p) if p else np.zeros(0, np.uint8)
        a = a[:len(a) // 2 * 2].reshape(-1, 2)
        a = a[a[:, 0] > 0]
        out.append((a[:, 0].copy(), a[:, 1].copy()))
    return out


def split_channels(raw: bytes, depth: int = DEPTH) -> list[np.ndarray]:
    """Return 16 packed-bit arrays (uint8, LSB-first), depth/8 bytes each."""
    parts = channel_payloads(raw)
    out = []
    nbytes = -(-depth // 8)
    for p in parts:
        # channels that were disabled (not sent by the device) come back as all-low
        a = np.concatenate(p) if p else np.zeros(nbytes, np.uint8)
        out.append(a[:nbytes])
    return out


@dataclass
class Capture:
    raw: bytes
    t_start: float                      # host wall-clock when 0x12 was sent
    rate: int = SAMPLE_RATE
    depth: int = DEPTH                  # samples per channel requested
    channels: tuple = tuple(range(NCH))  # enabled (recorded) channels, 0-based
    rle: bool = False                   # raw holds an RLE stream (see split_rle)
    _ch: list | None = field(default=None, repr=False)
    _runs: list | None = field(default=None, repr=False)

    @property
    def runs(self) -> list[tuple[np.ndarray, np.ndarray]]:
        """RLE captures only: per channel (counts, values), not expanded."""
        if not self.rle:
            raise ATKError("not an RLE capture")
        if self._runs is None:
            self._runs = split_rle(self.raw)
        return self._runs

    @property
    def truncated(self) -> bool:
        """RLE capture that ended early because the device memory filled up (channels are
        still aligned at their end, verified 2026-12-02)."""
        return self.rle and self.nsamples < self.depth

    @property
    def packed(self) -> list[np.ndarray]:
        """16 packed-bit arrays. For RLE captures this expands everything in memory
        (depth/8 bytes per channel) — use analysis.signals_from_capture() instead."""
        if self._ch is None:
            if self.rle:
                n = self.nsamples // 8
                # channels are aligned at the end (different surplus at the start)
                self._ch = [np.repeat(v, c)[-n:] if len(c) else np.zeros(n, np.uint8) for c, v in self.runs]
            else:
                self._ch = split_channels(self.raw, self.depth)
        return self._ch

    @property
    def nsamples(self) -> int:
        if self.rle:   # may be less than depth: the device stops when its memory is full
            have = [int(c.sum(dtype=np.int64)) * 8 for c, _ in self.runs if len(c)]
            return min(have + [self.depth])
        return min(len(p) for p in self.packed) * 8

    def bits(self, ch: int) -> np.ndarray:
        return np.unpackbits(self.packed[ch], bitorder="little")

    def samples16(self) -> np.ndarray:
        """uint16 per sample, bit n = channel n (sigrok logic layout)."""
        n = self.nsamples
        s = np.zeros(n, dtype="<u2")
        for c in range(NCH):
            s |= self.bits(c)[:n].astype("<u2") << c
        return s


# ---------------------------------------------------------------------------
# Device
# ---------------------------------------------------------------------------

def _location(dev) -> str:
    """USB location "bus-port.port…" (stable while the analyzer stays in the same socket)."""
    ports = dev.getPortNumberList() or []
    return f"{dev.getBusNumber()}-" + ".".join(map(str, ports)) if ports else f"{dev.getBusNumber()}-0"


def list_devices() -> list[dict]:
    """Analyzers on USB: [{"location": "3-2", "bus": 3, "address": 11}, …]."""
    out = []
    with usb1.USBContext() as ctx:
        for dev in ctx.getDeviceIterator(skip_on_error=True):
            if dev.getVendorID() == VID and dev.getProductID() == PID:
                out.append({"location": _location(dev), "bus": dev.getBusNumber(),
                            "address": dev.getDeviceAddress()})
    return out


class ATK:
    def __init__(self, n_urbs: int = 32, verbose: bool = True,
                 rearm: str = "fast", cfg1: bool = True, drain_ms: int = 30,
                 depth: int = DEPTH, sample_rate: int = SAMPLE_RATE,
                 threshold_v: float = P.DEFAULT_THRESHOLD_V, device: str | None = None):
        """device: USB location ("3-2", see list_devices()) when several analyzers are plugged
        in; default: the first one found (or $ATK_DEVICE)."""
        self.device = device or os.environ.get("ATK_DEVICE") or None
        self.location: str | None = None
        self.n_urbs = n_urbs
        self.depth = depth
        self.sample_rate = sample_rate
        self.threshold_v = threshold_v
        self.rearm, self.cfg1, self.drain_ms = rearm, cfg1, drain_ms
        self.verbose = verbose
        self.ctx: usb1.USBContext | None = None
        self.h: usb1.USBDeviceHandle | None = None
        self.cancel = threading.Event()   # set from another thread to abort a running capture
        self.state = "closed"          # closed → open → idle (START accepted) → (capturing)
        self.identity: dict | None = None

    # -- lifecycle ---------------------------------------------------------
    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def open(self):
        self.ctx = usb1.USBContext()
        self.ctx.open()
        found = [d for d in self.ctx.getDeviceIterator(skip_on_error=True)
                 if d.getVendorID() == VID and d.getProductID() == PID]
        if self.device:
            found = [d for d in found if _location(d) == self.device]
        if not found:
            self.ctx.close()
            self.ctx = None
            where = f" at USB location {self.device}" if self.device else ""
            raise ATKError(f"analyzer 1a86:ffcc not found{where} (plugged in? udev rule? "
                           f"present: {', '.join(d['location'] for d in list_devices()) or 'none'})")
        self.location = _location(found[0])
        self.h = found[0].open()
        try:
            if self.h.kernelDriverActive(0):
                self.h.detachKernelDriver(0)
        except usb1.USBError:
            pass
        self.h.claimInterface(0)
        self.state = "open"

    def close(self):
        if self.h:
            try:
                if self.state == "capturing":
                    self._write(P.CMD_STOP)
                if self.state in ("idle", "capturing"):
                    self.sleep()
                self.h.releaseInterface(0)
            except usb1.USBError:
                pass
            self.h.close()
        if self.ctx:
            self.ctx.close()
        self.h = self.ctx = None
        self.state = "closed"

    # -- low level ---------------------------------------------------------
    def _v(self, msg):
        if self.verbose:
            log(msg)

    def _write(self, payload: bytes, name: str = ""):
        self.h.bulkWrite(EP_OUT, payload, timeout=P.WRITE_TIMEOUT)
        if name:
            self._v(f"    TX {name:<16} {payload[:8].hex()}")

    def _read(self, size=512, timeout=100) -> bytes | None:
        try:
            d = self.h.bulkRead(EP_IN, size, timeout=timeout)
            return bytes(d) if d else None
        except usb1.USBErrorTimeout:
            return None

    def _drain(self, size=512, timeout=100, quiet=2, limit=100000) -> list[bytes]:
        out, q = [], 0
        while q < quiet and len(out) < limit:
            d = self._read(size, timeout)
            if d is None:
                q += 1
            else:
                out.append(d)
                q = 0
        return out

    # -- boot --------------------------------------------------------------
    def _flush_stream(self, window: float = 0.5) -> bool:
        """Empty what the analyzer still sends. If data keeps coming for `window` seconds, a
        capture from an earlier session (killed mid-capture) is still streaming: STOP it.
        Returns True if one was stopped."""
        t_end, quiet = time.monotonic() + window, 0
        while time.monotonic() < t_end:
            if self._read(XFER, 50) is None:
                quiet += 1
                if quiet >= 2:
                    return False
            else:
                quiet = 0
        self._v("[boot] a capture is still streaming — STOP")
        self._write(P.CMD_STOP, "STOP")
        self._drain(XFER, 200, quiet=2)
        return True

    def _probe(self, tries=40) -> dict | None:
        self._flush_stream()
        self._drain(512, 50, quiet=2)
        for _ in range(tries):
            self._write(P.CMD_PROBE)
            for d in self._drain(512, 100, quiet=2, limit=20000):
                ident = P.parse_identity(d)
                if ident:
                    return ident
            time.sleep(0.05)
        return None

    def boot(self):
        """Phases 2–6. Leaves the device idle with CMD_START accepted."""
        self._v("[boot] probe")
        ident = self._probe()
        if not ident:
            raise ATKError("no identity response (FPGA not initialised?)")
        self.identity = ident
        if ident["mode"] != "application":
            raise ATKError(f"device is in {ident['mode']} mode — replug it")
        self._write(P.CMD_PROBE_7, "PROBE_7")              # as ATK-Logic (see the end of boot)
        self._drain(512, 100, quiet=1)

        self._write(P.CMD_CFG_0, "CFG_0")
        self._write(P.CMD_CFG_1, "CFG_1")
        self._drain(512, 100)

        self._write(P.CMD_FPGA, "FPGA")
        cap, tail = None, []
        # The analyzer keeps repeating its capability reply (identical 2048-byte chunks); only
        # chunks of another kind mean a capture is still running from an earlier session.
        for d in [self._read(2048, 200)] + [self._read(2048, 100) for _ in range(3)]:
            if d is None:
                continue
            if "fpga_version" not in self.identity:
                self.identity.update(P.parse_device_info(d))
            c = P.parse_capability(d)
            if cap is None:
                cap = c or None
            elif not c:
                tail.append(d)
        if cap is None:
            raise ATKError("no capability response to CMD_FPGA")
        pre_armed = bool(tail)
        self._v(f"    {P.describe_device(self.identity)}")
        self._v(f"    capability ok, pre_armed={pre_armed}")

        if pre_armed:
            self._write(P.CMD_STOP, "STOP")
            self._drain(XFER, 200, quiet=2)
            self._second_session()
        else:
            time.sleep(0.3)
            self._write(P.CMD_PARAM_EF, "PWM1 stop")
            self._write(P.CMD_PARAM_C9, "PWM0 stop")
            time.sleep(0.03)
            self._write(P.CMD_START, "START")
            t_sleep = time.monotonic()
            if not self._drain(512, 100, quiet=1):
                raise ATKError("CMD_START not acknowledged")
            self._stay_awake(t_sleep)                  # (_second_session ends with it too)
        self.state = "idle"

    def _stay_awake(self, t_sleep: float, at: float = 0.9):
        """End of the connect as ATK-Logic does it, so the LED stays green. CMD_START is the
        sleep command (`0a 87 00`): the FPGA powers down over about a second. A wake sent
        `at` ≈ 0.9 s after it keeps it awake for good; one sent at once or later than ~1.3 s
        is ignored and the LED goes red a few seconds later (tested 2026-12-03 with ATK-Logic's
        connect replayed byte for byte). ATK-Logic then wakes again 0.1 s later."""
        time.sleep(max(0.0, t_sleep + at - time.monotonic()))
        self._write(P.CMD_CFG_1, "WAKE")
        self._drain(512, 100, quiet=1)
        time.sleep(0.1)
        self.wake()

    def wake(self):
        """FPGA active (`0a 87 01`, the vendor's fpgaActive): the device LED shows green
        ("connected"). CMD_START is the sleep command `0a 87 00`, after which it stays red."""
        self._write(P.CMD_CFG_1, "WAKE")
        self._drain(512, self.drain_ms, quiet=1)

    def sleep(self):
        """FPGA dormant (`0a 87 00`), as the vendor app does on exit: LED back to red."""
        self._write(P.CMD_CFG_0, "SLEEP")
        self._drain(512, self.drain_ms, quiet=1)

    def _second_session(self, settle=1.72):
        """ATK's re-arm after STOP (observed in atk_live_capture.pcapng)."""
        self._write(P.CMD_START_A, "START_A")
        self._drain(512, 100, quiet=1)
        time.sleep(settle)
        self._write(P.CMD_CFG_1, "CFG_1")
        self._drain(512, 100)
        self._write(P.CMD_PARAM_EF, "PWM1 stop")
        self._write(P.CMD_PARAM_C9, "PWM0 stop")
        self._write(P.CMD_TYPE_18, "TYPE_18")
        time.sleep(0.03)
        self._write(P.CMD_START, "START")
        t_sleep = time.monotonic()
        if not self._drain(512, 100, quiet=1):
            raise ATKError("CMD_START (re-arm) not acknowledged")
        self._stay_awake(t_sleep)

    def init(self, allow_atk: bool = False):
        """Boot the analyzer. The vendor app is NOT needed (verified after a real power
        cycle, 2026-11-28); allow_atk=True keeps the old fallback of launching ATK-Logic
        once if the device does not answer the probe."""
        try:
            self.boot()
            return
        except ATKError as e:
            if not allow_atk:
                raise
            self._v(f"[init] {e} — initialising FPGA via ATK-Logic")
        self.close()
        run_atk_init()
        time.sleep(0.5)
        self.open()
        self.boot()

    # -- PWM outputs ---------------------------------------------------------
    def pwm(self, channel: int, freq_hz: float, duty_percent: float = 50.0):
        """Start PWM output 0 or 1 (header pins PWM0 / PWM1, 3.3 V, 1 Hz … 20 MHz)."""
        if self.state == "capturing":
            raise ATKError("cannot change PWM during a capture")
        self._fpga_prepare()
        self._write(P.pwm_command(channel, freq_hz, duty_percent), f"PWM{channel} start")
        self._drain(512, self.drain_ms, quiet=1)

    def pwm_stop(self, channel: int | None = None):
        """Stop PWM output 0, 1, or both (None)."""
        self._fpga_prepare()
        for ch in ((0, 1) if channel is None else (channel,)):
            self._write(P.pwm_stop_command(ch), f"PWM{ch} stop")
        self._drain(512, self.drain_ms, quiet=1)

    def _fpga_prepare(self):
        """CMD_CFG_1 before an FPGA command outside the capture sequence — without it the
        device ignores the command (the vendor app sends it 100 ms before every PWM change)."""
        self._write(P.CMD_CFG_1, "CFG_1")
        self._drain(512, self.drain_ms, quiet=1)
        time.sleep(0.1)

    # -- capture -----------------------------------------------------------
    def capture(self, timeout: float | None = None, rearm: str | None = None,
                cfg1: bool | None = None, drain_ms: int | None = None,
                depth: int | None = None, sample_rate: int | None = None,
                threshold_v: float | None = None, trigger: dict[int, str] | None = None,
                trigger_position: float = 0.01, trigger_timeout: float = 30.0,
                buffer: bool | None = None, channels=None,
                rle: bool = False) -> Capture:
        """One full capture (`depth` samples/channel at SAMPLE_RATE), then return to idle.
        depth: samples per channel (default self.depth = 10 M); rounded up to a multiple of 8.
        sample_rate: Hz, one of atk.protocol.SAMPLE_RATES (1 MHz … 1 GHz; default 20 MHz;
               1 GHz needs ≤ 8 channels).
               While rate × channels ≤ 320 MHz the data streams in real time (20 MHz × 16,
               50 MHz × 6, …) and captures can be long (16 channels: 1 G samples); otherwise
               the device buffers what USB can't carry in its 3.5 Gbit memory.
               A capture that still overflows raises ATKError("device memory overflow …").
               See atk.protocol.max_depth().
        threshold_v: input threshold in volts (−5 … +5, default 1.6).
        trigger: hardware trigger, {channel (0-based): 'R' rising | 'F' falling | 'C' any edge |
               '1' high | '0' low}; all conditions must hold at once. None = start immediately.
        trigger_position: fraction of the capture recorded before the trigger (0 … 1).
        trigger_timeout: extra seconds to wait for the trigger condition.
        channels: channels to record (0-based, default all 16). The device only sends enabled
               channels, so fewer channels = less data per capture; disabled channels read low.
        buffer: device buffer mode (flag 0x80). Default: on when a trigger with a pre-trigger
               part is set — without it the device starts recording at the trigger instead.
               Pre-trigger alignment is ±1 frame (16 256 samples).
        rle: hardware run-length encoding (implies buffer mode): `depth` may exceed the device
               memory, the capture ends early (Capture.nsamples < depth) if it fills up.
        rearm: "fast" = STOP only (≈0.65 s/capture), "full" = ATK's second-session
               sequence (≈3.5 s/capture, closest to the vendor app)."""
        # the device pads the last byte of each channel with 0x55/0xAA bits, so keep the
        # depth byte-aligned: round up to a multiple of 8 samples
        depth = -(-int(depth or self.depth) // 8) * 8
        rate = int(sample_rate or self.sample_rate)
        thr = self.threshold_v if threshold_v is None else threshold_v
        enabled = tuple(sorted(set(range(NCH)) if channels is None else {int(c) for c in channels}))
        if not enabled or not all(0 <= c < NCH for c in enabled):
            raise ATKError("channels must be a non-empty set of 0 … 15")
        if len(enabled) > P.MAX_CHANNELS.get(rate, NCH):
            raise ATKError(f"{rate / 1e6:g} MHz supports at most {P.MAX_CHANNELS[rate]} channels "
                           f"({len(enabled)} enabled)")
        if buffer is None:
            buffer = rle or (bool(trigger) and trigger_position > 0)
        limit = P.max_depth(rate, len(enabled), buffer, rle)
        if depth > limit:
            raise ATKError(f"depth {depth:,} exceeds the limit of {limit:,} samples per channel for "
                           f"this rate, channel count and mode")
        expected = data_frames(depth, len(enabled))
        if timeout is None:   # acquisition time + USB transfer (~30 MB/s, ~2 bytes per sample)
            timeout = 3.0 + 1.5 * (depth / rate + depth * 2 / 30e6) + (trigger_timeout if trigger else 0)
        rearm = rearm or self.rearm
        cfg1 = self.cfg1 if cfg1 is None else cfg1
        dm = drain_ms or self.drain_ms
        if self.state != "idle":
            raise ATKError(f"device not idle (state={self.state})")
        if cfg1:
            self._write(P.CMD_CFG_1, "CFG_1")
            self._drain(512, dm, quiet=1)
        if not 0 <= trigger_position <= 1:
            raise ATKError("trigger_position must be between 0 and 1")
        default = (depth == DEPTH and rate == SAMPLE_RATE and thr == P.DEFAULT_THRESHOLD_V
                   and trigger_position == 0.01 and not buffer and not rle)
        self._write(P.CMD_SAMPLE_RATE if default else
                    P.capture_params_command(depth, trigger_fraction=trigger_position,
                                             sample_rate=rate, threshold_v=thr, buffer=buffer,
                                             rle=rle),
                    "SAMPLE_RATE")

        chunks: list[bytes] = []
        st = {"data": 0, "done": False, "pending": 0, "resubmit": True, "err": 0}

        def cb(t):
            s = t.getStatus()
            if s == usb1.TRANSFER_COMPLETED:
                n = t.getActualLength()
                if n:
                    buf = bytes(t.getBuffer()[:n])
                    keep = False
                    for o in range(0, n - FRAME + 1, FRAME):
                        ty = buf[o] | buf[o + 1] << 8
                        keep = keep or ty not in (0x050A, 0x060A)   # progress / idle frames
                        if ty == 0x010A:
                            st["data"] += 1
                        elif ty == 0x060A and st["data"] and not st["done"]:
                            st["done"] = True
                            st["end_status"] = buf[o + 0x600]   # header byte 6: 1 = memory overflow
                    if keep:
                        chunks.append(buf)
            elif s != usb1.TRANSFER_CANCELLED:
                st["err"] += 1
            if st["resubmit"] and not st["done"] and s in (usb1.TRANSFER_COMPLETED,
                                                           usb1.TRANSFER_TIMED_OUT):
                t.submit()
            else:
                st["pending"] -= 1

        xfers = []
        for _ in range(self.n_urbs):
            t = self.h.getTransfer()
            t.setBulk(EP_IN, XFER, callback=cb, timeout=0)
            t.submit()
            xfers.append(t)
        st["pending"] = len(xfers)
        time.sleep(0.01)

        self.state = "capturing"
        t0 = time.time()
        all_on = len(enabled) == NCH
        self._write(P.simple_trigger_command(trigger, enabled=set(enabled)) if (trigger or not all_on)
                    else P.CMD_TRIGGER_CFG, "TRIGGER_CFG")
        end = time.monotonic() + timeout
        while not st["done"] and time.monotonic() < end and not self.cancel.is_set():
            self.ctx.handleEventsTimeout(tv=0.02)
        st["resubmit"] = False
        for t in xfers:
            try:
                t.cancel()
            except usb1.USBError:
                pass
        e2 = time.monotonic() + 1
        while st["pending"] > 0 and time.monotonic() < e2:
            self.ctx.handleEventsTimeout(tv=0.02)

        raw = b"".join(chunks)
        self._v(f"    stream {len(raw)} B, {st['data']} data frames, "
                f"{time.time() - t0:.2f}s, errors={st['err']}")

        # stop + return to idle
        self._write(P.CMD_STOP, "STOP")
        self._drain(XFER, dm, quiet=2)
        if rearm == "full":
            self._second_session()
        self.state = "idle"

        cancelled = self.cancel.is_set()
        self.cancel.clear()
        if cancelled and not st["done"]:
            raise ATKError("capture cancelled")
        if rle and st["done"]:
            return Capture(raw=raw, t_start=t0, rate=rate, depth=depth, channels=enabled, rle=True)
        if st.get("end_status"):
            raise ATKError(f"device memory overflow: {rate / 1e6:g} MHz × {len(enabled)} channels is faster "
                           f"than USB can carry and {depth:,} samples did not fit in the analyzer's memory "
                           f"({st['data']}/{expected} data frames arrived) — shorten the capture, lower the "
                           f"rate or record fewer channels")
        if rle or st["data"] < expected:
            raise ATKError(f"incomplete capture: {st['data']}/{expected} data frames")
        return Capture(raw=raw, t_start=t0, rate=rate, depth=depth, channels=enabled)

    def roll(self, sample_rate: int | None = None, channels=None, threshold_v: float | None = None,
             chunk_s: float = 0.5, duration: float | None = None):
        """Roll mode: one gap-free stream until stopped (collect type 3, the second trailer byte
        of 0x12; DL16 since FPGA 222). Yields (first_sample, [16 analysis.Signal]) for every
        `chunk_s` of data; stop by leaving the loop (or after `duration` seconds). Streams only
        while rate × channels ≤ 320 MS/s. Verified: 10 s at 20 MS/s × 16 channels, no sample lost.

            for start, sigs in atk.roll(sample_rate=1_000_000, channels=[1, 2]):
                ...                                   # break to stop
        """
        from atk import analysis as A
        rate = int(sample_rate or self.sample_rate)
        thr = self.threshold_v if threshold_v is None else threshold_v
        enabled = tuple(sorted(set(range(NCH)) if channels is None else {int(c) for c in channels}))
        if not enabled or not all(0 <= c < NCH for c in enabled):
            raise ATKError("channels must be a non-empty set of 0 … 15")
        if not P.streams(rate, len(enabled)):
            raise ATKError(f"roll mode needs rate × channels ≤ {P.STREAM_MAX_BITS_S / 1e6:g} MS/s "
                           f"({rate / 1e6:g} MHz × {len(enabled)})")
        if self.state != "idle":
            raise ATKError(f"device not idle (state={self.state})")
        chunk = max(1, int(rate * chunk_s) // 8)                  # bytes per channel per chunk
        self._write(P.CMD_CFG_1, "CFG_1")
        self._drain(512, self.drain_ms, quiet=1)
        self._write(P.capture_params_command(max(8, rate // 8 * 8), trigger_fraction=0, sample_rate=rate,
                                             threshold_v=thr), "PARAMS")
        bufs: list[bytes] = []
        st = {"go": True, "pending": 0, "err": 0}

        def cb(t):
            s = t.getStatus()
            if s == usb1.TRANSFER_COMPLETED and t.getActualLength():
                bufs.append(bytes(t.getBuffer()[:t.getActualLength()]))
            elif s not in (usb1.TRANSFER_COMPLETED, usb1.TRANSFER_CANCELLED, usb1.TRANSFER_TIMED_OUT):
                st["err"] += 1
            if st["go"] and s in (usb1.TRANSFER_COMPLETED, usb1.TRANSFER_TIMED_OUT):
                t.submit()
            else:
                st["pending"] -= 1

        xfers = []
        for _ in range(self.n_urbs):
            t = self.h.getTransfer()
            t.setBulk(EP_IN, XFER, callback=cb, timeout=0)
            t.submit()
            xfers.append(t)
        st["pending"] = len(xfers)
        nib = P.parse_fpga_command(P.simple_trigger_command({}, enabled=set(enabled)))["payload"][:NCH // 2]
        self.state = "capturing"
        self.cancel.clear()
        self._write(P.fpga_command(0x12, nib + bytes([0, 1])), "ROLL")
        t0 = time.monotonic()
        pend = {c: bytearray() for c in enabled}                 # per-channel bytes not yet yielded
        last = {c: None for c in enabled}
        pos = 0
        try:
            while not self.cancel.is_set() and (duration is None or time.monotonic() - t0 < duration):
                self.ctx.handleEventsTimeout(tv=0.02)
                if st["err"]:
                    raise ATKError("USB error during roll mode")
                while bufs:
                    raw = bufs.pop(0)
                    for c, pieces in enumerate(channel_payloads(raw)):
                        if c in pend:
                            for p in pieces:
                                pend[c] += p.tobytes()
                while all(len(pend[c]) >= chunk for c in enabled):
                    sigs = []
                    for c in range(NCH):
                        if c not in pend:
                            sigs.append(A.Signal(0, np.zeros(0, np.int32), chunk * 8))
                            continue
                        p = np.frombuffer(bytes(pend[c][:chunk]), np.uint8)
                        del pend[c][:chunk]
                        l0, e = A.packed_edges(p)
                        if last[c] is not None and l0 != last[c]:
                            e = np.concatenate([[0], e]).astype(np.int32)   # edge at the chunk border
                        sigs.append(A.Signal(l0 if last[c] is None else last[c], e, chunk * 8))
                        last[c] = int(p[-1] >> 7)
                    yield pos, sigs
                    pos += chunk * 8
        finally:
            st["go"] = False
            self._write(P.CMD_STOP, "STOP")
            for t in xfers:
                try:
                    t.cancel()
                except usb1.USBError:
                    pass
            end = time.monotonic() + 1
            while st["pending"] > 0 and time.monotonic() < end:
                self.ctx.handleEventsTimeout(tv=0.02)
            self._drain(XFER, self.drain_ms, quiet=2)
            self.cancel.clear()
            self.state = "idle"


def run_atk_init(timeout=30):
    """Launch ATK-Logic until it reports the device connected, then SIGKILL it
    (SIGKILL keeps the FPGA initialised)."""
    env = dict(os.environ, LD_LIBRARY_PATH=ATK_LIBS)
    p = subprocess.Popen([ATK_BIN], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env=env, text=True, bufsize=1)
    end = time.monotonic() + timeout
    try:
        while time.monotonic() < end:
            line = p.stdout.readline()
            if ATK_MARKER in line:
                log(f"[init] ATK: {line.strip()}")
                return
            if p.poll() is not None:
                break
        raise ATKError("ATK-Logic did not connect to the device")
    finally:
        try:
            os.kill(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()
