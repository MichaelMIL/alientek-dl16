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
    """Parse the Phase 3 identity response (0A 81 01 61 ...)."""
    if len(data) < 8 or data[0] != 0x0A or data[1] != 0x81:
        return {}
    return {
        "magic":    data[0],
        "cmd":      data[1],
        "status":   data[2],
        "revision": chr(data[3]) if 32 <= data[3] < 127 else hex(data[3]),
        "fw_major": data[5],
        "fw_minor": data[6],
        "n_ifaces": data[8] if len(data) > 8 else None,
    }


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
