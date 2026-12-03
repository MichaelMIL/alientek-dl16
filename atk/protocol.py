"""
atk.protocol — ATK DL16 Plus USB protocol constants.

Every command payload is verbatim from USB traces of the vendor app (see
docs/protocol.md). 510-byte commands carry 8 meaningful bytes; 2048-byte commands are
four 512-byte records whose 16-bit words interleave into `0a type len payload tail`.
The 4-byte tail is an unknown checksum, so only these captured commands can be sent.
"""

VENDOR_ID     = 0x1a86
PRODUCT_ID    = 0xffcc
EP_OUT        = 0x02
EP_IN         = 0x81
WRITE_TIMEOUT = 5000   # ms
READ_TIMEOUT  = 200    # ms
DRAIN_QUIET   = 12     # consecutive empty polls before drain() returns
MAX_FF_POLLS  = 14     # max 0xFF responses before giving up


# ---------------------------------------------------------------------------
# Static command payloads (identical across all sessions)
# ---------------------------------------------------------------------------

def _pad(header: bytes, total: int) -> bytes:
    return header + bytes(total - len(header))


# Phase 2/3 — 510-byte probe (only first 8 bytes matter to device)
CMD_PROBE = _pad(bytes([0x0A, 0x81, 0x0B, 0x00, 0x00, 0x00, 0x00, 0x00]), 510)
# ATK-Logic's second probe right after the identity (byte 8 = 7); part of the connect sequence
# that keeps the FPGA awake (LED green), see ATK.boot()
CMD_PROBE_7 = _pad(bytes([0x0A, 0x81, 0x0B, 0x00, 0x00, 0x00, 0x00, 0x00, 0x07]), 510)

# Phase 4 — 510-byte channel config (byte[2] = channel index)
def cmd_channel(channel: int) -> bytes:
    return _pad(bytes([0x0A, 0x87, channel & 0xFF, 0x0B, 0x00, 0x00, 0x00, 0x00]), 510)

CMD_CFG_0 = cmd_channel(0)
CMD_CFG_1 = cmd_channel(1)

# 2048-byte commands are FOUR 512-byte records. Each record is [00 00] + 6 payload
# bytes + 504 zeros. Records 1-3 are NOT padding — they carry parameters (and what
# looks like a checksum in records 2-3). Zero-filling them (as earlier versions did
# for everything except CMD_FPGA) makes the device silently ignore the command.
# All values below are verbatim from atk_live_capture.pcapng and are static across
# both boot captures.
def _cmd2048(*records: str) -> bytes:
    assert len(records) == 4
    out = b""
    for r in records:
        body = bytes.fromhex(r)
        assert len(body) <= 6
        out += b"\x00\x00" + body + bytes(510 - len(body))
    assert len(out) == 2048
    return out

# ---------------------------------------------------------------------------
# FPGA command encoder (reverse-engineered from ATK-Logic, see docs/protocol.md §3.2)
#
#   USBControl::Write(type, payload, n) → data = [type, n+1, payload…]
#   USBControl::Write(data, n)          → 8×00 · 0a · data · 0b · gCRC32(data) (LE u32)
#   SendToLIBUSB                        → zero-pad to a multiple of 2048 bytes
#   logic_analyzer_convert_to_device()  → per 2048-byte block, 16-bit word 4i+k
#                                         goes to offset 0x200·k + 2i
# ---------------------------------------------------------------------------

def _crc_table() -> list[int]:
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ (0xEDB88320 if c & 1 else 0)
        t.append(c)
    return t


_CRC_TABLE = _crc_table()


def gcrc32(data: bytes) -> int:
    """The vendor's gCRC32(): reflected CRC-32 (zlib table) with the register starting at
    0 instead of 0xFFFFFFFF, result inverted. Covers [type, len, payload] only."""
    crc = 0
    for b in data:
        crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ b) & 0xFF]
    return ~crc & 0xFFFFFFFF


def to_device(buf: bytes) -> bytes:
    """Zero-pad to a multiple of 2048 and interleave 16-bit words over 4×512-byte lanes."""
    n = -(-len(buf) // 2048) * 2048 or 2048
    src = buf + bytes(n - len(buf))
    out = bytearray(n)
    for blk in range(0, n, 2048):
        for i in range(256):
            for k in range(4):
                w = blk + 8 * i + 2 * k
                o = blk + 0x200 * k + 2 * i
                out[o:o + 2] = src[w:w + 2]
    return bytes(out)


def from_device(raw: bytes) -> bytes:
    """Inverse of to_device() (logic_analyzer_convert_to_pc in the vendor app)."""
    out = bytearray(len(raw) - len(raw) % 2048)
    for blk in range(0, len(out), 2048):
        for i in range(256):
            for k in range(4):
                o = blk + 0x200 * k + 2 * i
                w = blk + 8 * i + 2 * k
                out[w:w + 2] = raw[o:o + 2]
    return bytes(out)


def fpga_command(cmd_type: int, payload: bytes = b"") -> bytes:
    """Build a complete 2048-byte FPGA command with a valid checksum."""
    if len(payload) > 254:
        raise ValueError("payload too long (max 254 bytes)")
    data = bytes([cmd_type & 0xFF, len(payload) + 1]) + bytes(payload)
    buf = bytes(8) + b"\x0a" + data + b"\x0b" + gcrc32(data).to_bytes(4, "little")
    return to_device(buf)


def parse_fpga_command(cmd: bytes) -> dict:
    """Decode a 2048-byte FPGA command: type, payload, and whether its checksum is valid."""
    buf = from_device(cmd)
    if buf[8] != 0x0A:
        raise ValueError("not an FPGA command (no 0x0a marker)")
    n = buf[10] + 1
    data = buf[9:9 + n]
    crc = int.from_bytes(buf[10 + n:14 + n], "little")
    return {"type": data[0], "payload": bytes(data[2:]), "crc": crc,
            "crc_ok": crc == gcrc32(data), "terminator_ok": buf[9 + n] == 0x0B}


DEFAULT_DEPTH = 10_000_000
DEFAULT_RATE = 20_000_000
DEFAULT_THRESHOLD_V = 1.6

# Sample-rate index (byte 2 of command 0x11) → samples per second. Each rate verified on
# hardware with all 16 channels against a 115 200-baud UART signal (bit width in samples).
# Index 14 (1 GHz) needs ≤ 8 enabled channels; 0 and 15 fall back to 500 MHz.
SAMPLE_RATES = {1: 1_000_000, 2: 2_000_000, 3: 4_000_000, 4: 5_000_000, 5: 10_000_000,
                6: 20_000_000, 7: 25_000_000, 8: 40_000_000, 9: 50_000_000,
                10: 100_000_000, 11: 200_000_000, 12: 250_000_000, 13: 500_000_000,
                14: 1_000_000_000}
MAX_CHANNELS = {1_000_000_000: 8}   # rate → most channels that can be enabled
RATE_INDEX = {hz: i for i, hz in SAMPLE_RATES.items()}
STREAM_MAX_RATE = 20_000_000      # streams on all 16 channels; fewer channels stream faster:
STREAM_MAX_BITS_S = 320_000_000   # rate × channels up to this streams, above the device buffers
DEVICE_MEMORY_BITS = 3_500_000_000  # limit of a buffered capture (depth × channels)
MAX_STREAM_BITS = 16_000_000_000  # host limit of a streamed capture (2 GB of raw data)
MAX_DEPTH = 2_000_000_000         # edge lists use int32 sample indices
USB_DRAIN_BYTES_S = 30_000_000    # conservative rate at which a buffered capture is sent out


def streams(rate: int, channels: int, buffer: bool = False) -> bool:
    """True if a capture is sent in real time instead of from the device memory."""
    return not buffer and rate * channels <= STREAM_MAX_BITS_S


def max_depth(rate: int, channels: int, buffer: bool = False, rle: bool = False) -> int:
    """Largest capture (samples per channel)."""
    if rle:
        return MAX_DEPTH
    if streams(rate, channels, buffer):
        return min(MAX_DEPTH, MAX_STREAM_BITS // channels // 8 * 8)
    if buffer:                                   # pre-trigger: everything goes through the memory
        return min(MAX_DEPTH, DEVICE_MEMORY_BITS // channels // 8 * 8)
    # too fast to stream: the device still sends data out while it records, so only the
    # shortfall against the USB rate has to fit in its memory
    per_sample = channels / 8 - USB_DRAIN_BYTES_S / rate          # bytes per sample that pile up
    lim = min(MAX_STREAM_BITS // channels, int(DEVICE_MEMORY_BITS / 8 / per_sample))
    return min(MAX_DEPTH, lim // 8 * 8)


def capture_params_command(depth: int = DEFAULT_DEPTH, trigger_fraction: float = 0.01,
                           sample_rate: int = DEFAULT_RATE, threshold_v: float = DEFAULT_THRESHOLD_V,
                           buffer: bool = False, rle: bool = False) -> bytes:
    """Command 0x11 (USBControl::ParameterSetting), as built by SessionController::start():

        byte 0   flags: 0x80 = buffer mode ("isBuffer"), 0x40 = RLE (buffer mode only)
        byte 1   input threshold, sign-magnitude in 0.1 V units (0x10 = +1.6 V)
        byte 2   sample-rate index (see SAMPLE_RATES)
        5 bytes  depth = samples per channel, little-endian
        5 bytes  trigger position = samples before the trigger (depth × fraction)
    """
    if sample_rate not in RATE_INDEX:
        raise ValueError(f"unsupported sample rate {sample_rate}; choose from {sorted(RATE_INDEX)}")
    if not -5.0 <= threshold_v <= 5.0:
        raise ValueError("threshold must be within ±5 V")
    if not 8 <= depth < 1 << 40:
        raise ValueError("depth out of range")
    if rle and not buffer:
        raise ValueError("RLE needs buffer mode")
    flags = (0x80 if buffer else 0x00) | (0x40 if rle else 0x00)
    t = int(abs(threshold_v) * 10 + 0.5)
    thr = (0x80 if threshold_v < 0 else 0) | t
    trig = int(depth * trigger_fraction)
    payload = bytes([flags, thr, RATE_INDEX[sample_rate]]) + int(depth).to_bytes(5, "little") \
        + trig.to_bytes(5, "little")
    return fpga_command(0x11, payload)


# Simple trigger (command 0x12, USBControl::SimpleTrigger), as built by
# SessionController::start(): one nibble per channel, two channels per byte (even channel
# in the high nibble), then two collect-type flags. Nibble = 0x8 if the channel is enabled
# + condition code.
TRIGGER_CODES = {"X": 7, "R": 1, "F": 2, "C": 3, "1": 4, "0": 0}
TRIGGER_NAMES = {"X": "don't care", "R": "rising edge", "F": "falling edge", "C": "any edge",
                 "1": "high", "0": "low"}


def simple_trigger_command(conditions: dict[int, str] | None = None,
                           enabled: set[int] | None = None, nch: int = 16) -> bytes:
    """conditions: {channel (0-based): 'R' | 'F' | 'C' | '1' | '0' | 'X'}; channels not listed
    are don't-care. enabled: channels marked enabled (default all) — the vendor app sets the
    0x8 bit for every channel shown in its channel list."""
    conditions = {int(k): v.upper() for k, v in (conditions or {}).items()}
    enabled = set(range(nch)) if enabled is None else set(enabled)
    for c, v in conditions.items():
        if v not in TRIGGER_CODES or not 0 <= c < nch:
            raise ValueError(f"bad trigger condition {c}: {v!r}")
    nib = [(0x8 if c in enabled else 0) | (TRIGGER_CODES[conditions.get(c, "X")] if c in enabled else 0)
           for c in range(nch)]
    payload = bytes((nib[2 * k] << 4) | nib[2 * k + 1] for k in range(nch // 2)) + bytes([0, 0])
    return fpga_command(0x12, payload)


# PWM outputs (command 0x17, USBControl::PWM), from SessionController::pwmStart/pwmStop:
#   start: [(ch << 4) + 0x11] [period u32 LE] [high time u32 LE], in 5 ns ticks (200 MHz)
#   stop:  [(ch + 1) << 4]     — the boot commands 0x17 20 / 0x17 10 are "stop PWM1 / PWM0"
PWM_CLOCK = 200_000_000


def pwm_command(channel: int, freq_hz: float, duty_percent: float) -> bytes:
    """Start PWM output `channel` (0 = PWM0, 1 = PWM1). Vendor range 1 Hz … 20 MHz, 3.3 V."""
    if channel not in (0, 1):
        raise ValueError("PWM channel must be 0 or 1")
    if not 1 <= freq_hz <= 20_000_000:
        raise ValueError("PWM frequency must be 1 Hz … 20 MHz")
    if not 0 <= duty_percent <= 100:
        raise ValueError("duty must be 0 … 100 %")
    period = int(PWM_CLOCK / freq_hz + 0.5)
    high = int(duty_percent / 100 * period + 0.5)
    return fpga_command(0x17, bytes([(channel << 4) + 0x11]) + period.to_bytes(4, "little")
                        + high.to_bytes(4, "little"))


def pwm_stop_command(channel: int) -> bytes:
    if channel not in (0, 1):
        raise ValueError("PWM channel must be 0 or 1")
    return fpga_command(0x17, bytes([(channel + 1) << 4]))


CMD_PWM1_STOP = pwm_stop_command(1)   # == CMD_PARAM_EF (historical name)
CMD_PWM0_STOP = pwm_stop_command(0)   # == CMD_PARAM_C9

# Phase 5 — FPGA config
CMD_FPGA        = _cmd2048("0a 10 00 00 00 00", "01 0b", "38 dd", "3a c2")

# Phase 6 — capture parameters (fire-and-forget)
CMD_PARAM_EF    = _cmd2048("0a 17 ef", "02 20", "0b 40", "08 ce")
CMD_PARAM_C9    = _cmd2048("0a 17 c9", "02 10", "0b ec", "38 17")

# STOP CAPTURE: type 0x15 — device responds with 0a 06 packets
CMD_STOP        = _cmd2048("0a 15", "01 0b", "7d 29", "4d bf")

# Phase 7 — arm data stream (sent after CMD_CFG_1 arm-status readback)
# type 0x11: sample-rate / depth config
CMD_SAMPLE_RATE = _cmd2048("0a 11 98 00 0b d0", "0e 00 00 a0 48 68",
                           "10 06 86 01 37 00", "80 96")
# type 0x12: trigger config — data stream (0a 04, 0a 01 ×N, 0a 06) starts right after
CMD_TRIGGER_CFG = _cmd2048("0a 12 ff ff b5 6e", "0b ff ff 00 00 00",
                           "ff ff 00 0b 00 00", "ff ff 0d c2 00 00")

# Phase 6 — 510-byte start capture
# byte[8] = 0x00 matches ATK live capture exactly and gets the capability-echo response
# that is required for Phase 7 to work (0xE0/0xF0 get a channel-ACK response instead)
CMD_START = _pad(bytes([0x0A, 0x87, 0x00, 0x0B, 0x00, 0x00, 0x00, 0x00,
                        0x00, 0x00, 0x00, 0x01, 0x00, 0x08, 0x00, 0x00]), 510)
# Second-session start (after STOP): byte[8]=0x37, used as a reset/wake before re-arm
CMD_START_A = _pad(bytes([0x0A, 0x87, 0x00, 0x0B, 0x00, 0x00, 0x00, 0x00,
                          0x37, 0x00, 0x00, 0x01, 0x00, 0x08, 0x00, 0x00]), 510)
# type 0x18 — appears in ATK second-session between CMD_PARAM_C9 and CMD_START_B
CMD_TYPE_18 = _cmd2048("0a 18", "01 0b", "30 57", "e3 0a")


# ---------------------------------------------------------------------------
# Response validation
# ---------------------------------------------------------------------------

def is_not_ready(data: bytes) -> bool:
    """Returns True if the device sent a 0xFF 'not ready' response."""
    return len(data) >= 8 and all(b == 0xFF for b in data[:8])


def parse_identity(data: bytes) -> dict:
    """Parse the MCU identity (0A 81 01 61 01 09 02 00 01 …), fields as the vendor app reads them.
    level: 1 = "Plus" model."""
    if len(data) < 9 or data[0] != 0x0A or data[1] != 0x81 or data[2] != 0x01:
        return {}
    return {
        "mode": {0x61: "application", 0x62: "bootloader"}.get(data[3], f"unknown 0x{data[3]:02x}"),
        "mcu_version": data[4] * 10 + data[5],       # 19 = "MFW:19" in the vendor log
        "hw_version": data[6],
        "level": data[8],
    }


def parse_device_info(data: bytes) -> dict:
    """Parse the FPGA reply to command 0x10: model name and FPGA version ("FFW:222")."""
    if len(data) < 2048 or data[0] != 0x0A or data[1] != 0x02:
        return {}
    d = from_device(data[:2048])
    if d[6] != 0x01:
        return {}
    return {"fpga_version": d[9] * 100 + d[10],
            "model": d[13:].split(b"\0", 1)[0].decode("ascii", "replace")}


def describe_device(info: dict | None) -> str:
    """One line for people: "DL16 Plus · MCU 19 · FPGA 222 · HW 2"."""
    if not info:
        return ""
    name = (info.get("model") or "DL16") + (" Plus" if info.get("level") == 1 else "")
    fpga = f" · FPGA {info['fpga_version']}" if info.get("fpga_version") is not None else ""
    return f"{name} · MCU {info.get('mcu_version')}{fpga} · HW {info.get('hw_version')}"


def parse_capability(data: bytes) -> dict:
    """Parse the Phase 5/6 capability response (0A 02 10 02 36 ...)."""
    if len(data) < 8 or data[0] != 0x0A or data[1] != 0x02:
        return {}
    fw_tag = ""
    if len(data) >= 1540:
        fw_tag = "".join(chr(b) if 32 <= b < 127 else "?" for b in data[1538:1540])
    return {
        "magic":      data[0],
        "type":       data[1],
        "sub_type":   data[2],
        "status":     data[3],
        "item_count": data[4],
        "fw_tag":     fw_tag,
    }
