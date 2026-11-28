"""
ATK Logic Analyzer — Boot Sequence Driver
0x1a86:0xffcc

Implements the full 6-phase boot sequence reverse-engineered from USB captures.
See boot_sequence.md for complete protocol documentation.

Run: python boot.py  (then replug the device)
"""

import usb.core
import usb.util
import usb.backend.libusb1
import threading
import queue
import time
import sys
import subprocess
from datetime import datetime

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Background reader — keeps IN URB permanently queued in kernel
# Device responds within ~17µs of a write; must be in-flight before write ends.
# ---------------------------------------------------------------------------

class Reader(threading.Thread):
    def __init__(self, dev, read_size: int = 512):
        super().__init__(daemon=True)
        self.dev        = dev
        self.read_size  = read_size
        self._q         = queue.Queue()
        self._stop_flag = threading.Event()

    def run(self):
        while not self._stop_flag.is_set():
            try:
                raw = self.dev.read(EP_IN, self.read_size, timeout=READ_TIMEOUT)
                self._q.put(("data", bytes(raw),
                             datetime.now().isoformat(timespec="microseconds")))
            except usb.core.USBTimeoutError:
                self._q.put(("timeout", None, None))
            except usb.core.USBError as e:
                self._q.put(("error", str(e), None))
                time.sleep(0.01)

    def set_read_size(self, size: int):
        self.read_size = size

    def request_stop(self):
        self._stop_flag.set()

    def read_one(self, timeout_s: float = 0.5) -> tuple[bytes | None, str]:
        """Read one packet from the queue. Returns (data, status)."""
        try:
            kind, data, ts = self._q.get(timeout=timeout_s)
            return (data, "data") if kind == "data" else (None, kind)
        except queue.Empty:
            return None, "empty"

    def drain(self, label: str, max_quiet: int = DRAIN_QUIET,
              skip_ff: bool = False) -> list[bytes]:
        """Collect packets until max_quiet consecutive non-data events. Returns list of payloads.
        skip_ff: treat 0xFF 'not-ready' responses as quiet (don't reset quiet counter).
        """
        packets, quiet = [], 0
        while quiet < max_quiet:
            data, status = self.read_one(timeout_s=READ_TIMEOUT / 1000 + 0.05)
            if status == "data":
                if skip_ff and is_not_ready(data):
                    quiet += 1  # 0xFF = device not ready, treat as quiet
                else:
                    quiet = 0
                    packets.append(data)
                    _log_rx(label, data)
            else:
                if status not in ("timeout", "empty"):
                    print(f"    RX error [{label}]: {status}")
                quiet += 1
        return packets


# ---------------------------------------------------------------------------
# USB helpers
# ---------------------------------------------------------------------------

def get_connected_device() -> usb.core.Device:
    """Use whichever device is currently connected — no replug required."""
    backend = usb.backend.libusb1.get_backend()
    if backend is None:
        raise RuntimeError("libusb1 not found.")
    dev = usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID, backend=backend)
    if dev is None:
        raise RuntimeError(f"Device {VENDOR_ID:#06x}:{PRODUCT_ID:#06x} not found.")
    print(f"  Using already-connected device: bus={dev.bus} device={dev.address}")
    return dev


def wait_for_device() -> usb.core.Device:
    backend = usb.backend.libusb1.get_backend()
    if backend is None:
        raise RuntimeError("libusb1 not found.")

    print(f"Waiting for {VENDOR_ID:#06x}:{PRODUCT_ID:#06x} — replug now...")
    already = set()
    for d in (usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID,
                             find_all=True, backend=backend) or []):
        already.add((d.bus, d.address))
    if already:
        print(f"  (already connected at {already} — unplug and replug)")

    spinner = ['|', '/', '-', '\\']
    tick = 0
    while True:
        time.sleep(0.05)
        for d in (usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID,
                                 find_all=True, backend=backend) or []):
            if (d.bus, d.address) not in already:
                print(f"\n  Appeared: bus={d.bus} device={d.address}")
                return d
        print(f"\r  Waiting {spinner[tick % 4]}", end='', flush=True)
        tick += 1


def open_device(dev: usb.core.Device, gentle: bool = False) -> usb.core.Device:
    for iface in range(4):
        try:
            if dev.is_kernel_driver_active(iface):
                dev.detach_kernel_driver(iface)
        except usb.core.USBError:
            pass
    if not gentle:
        dev.set_configuration(1)
    usb.util.claim_interface(dev, 0)
    if not gentle:
        try:
            dev.clear_halt(EP_OUT)
            dev.clear_halt(EP_IN)
        except usb.core.USBError:
            pass
        time.sleep(1.0)   # give device firmware time to finish internal boot
    return dev


def write_cmd(dev: usb.core.Device, payload: bytes, name: str = "") -> int:
    written = dev.write(EP_OUT, payload, timeout=WRITE_TIMEOUT)
    print(f"  TX {name:<16}  {written:4d}B  hdr={payload[:8].hex()}")
    return written


def _log_rx(label: str, data: bytes):
    status = "0xFF×not-ready" if is_not_ready(data) else f"hdr={data[:8].hex()}"
    print(f"    RX [{label:<14}]  {len(data):4d}B  {status}")


# ---------------------------------------------------------------------------
# Boot sequence
# ---------------------------------------------------------------------------

def arm_stream(dev: usb.core.Device, reader: "Reader", settle_s: float = 2.5):
    """Phase 7: CFG_1 → arm-status readback → 0x11 → 0x12. Stream starts after 0x12.
    settle_s: ATK's ~2.5s gap after CMD_START (user clicking Start) — kept for fidelity."""
    print(f"\n[ Phase 7: Arm data stream ]")
    time.sleep(settle_s)
    reader.set_read_size(512)
    write_cmd(dev, CMD_CFG_1, "CMD_CFG_1")
    st = reader.drain("arm_status", max_quiet=DRAIN_QUIET)  # cycling 0d→ff→01→0a, ~12×512B
    print(f"  Arm status : {len(st)} packet(s)")
    time.sleep(0.22)   # ATK waits ~220ms after CMD_CFG_1 before CMD_SAMPLE_RATE
    reader.set_read_size(16384)  # ATK queues 16KB IN URBs right after 0x11
    write_cmd(dev, CMD_SAMPLE_RATE, "CMD_SAMPLE_RATE")
    time.sleep(0.066)  # ATK waits ~66ms between CMD_SAMPLE_RATE and CMD_TRIGGER_CFG
    write_cmd(dev, CMD_TRIGGER_CFG, "CMD_TRIGGER_CFG")
    print(f"  Data stream armed — 16KB packets incoming.")


def boot(dev: usb.core.Device, keep_reader: bool = False, arm: bool = True) -> dict:
    """
    Run the full 6-phase boot sequence.
    keep_reader: if True, leave the Reader thread running and include it in result["reader"].
    arm: if False, stop after CMD_START is accepted (caller runs Phase 7 itself, e.g. stream.py).
    Returns a dict with parsed identity and capability info.
    Raises RuntimeError if the device does not respond correctly.
    """
    result = {}

    reader = Reader(dev, read_size=512)
    reader.start()
    print("  Reader thread started.\n")

    try:
        # --- Phase 1 done by OS (USB enumeration) ---

        # --- Pre-drain: flush any stale data (e.g. leftover capture stream) ---
        # Use skip_ff=True: 0xFF "not-ready" responses count as quiet so we don't spin
        # indefinitely when the device floods 0xFF on startup before CMD_PROBE is sent.
        stale = reader.drain("pre-drain", max_quiet=DRAIN_QUIET, skip_ff=True)
        if stale:
            print(f"  Pre-drain: flushed {len(stale)} stale packet(s).\n")

        # --- Phase 2: Probe + poll until device ready ---
        print("[ Phase 2: Device probe ]")
        identity = None
        for attempt in range(MAX_FF_POLLS + 1):
            write_cmd(dev, CMD_PROBE, "CMD_PROBE")
            pkts = reader.drain("probe", max_quiet=8)

            if not pkts:
                print(f"  Attempt {attempt+1}: no response")
                continue

            pkt = pkts[0]
            if is_not_ready(pkt):
                print(f"  Attempt {attempt+1}: device not ready (0xFF) — retrying...")
                time.sleep(0.1)
                continue

            # Got a real response
            identity = parse_identity(pkt)
            if identity:
                print(f"  Device ready after {attempt+1} attempt(s).")
                break
            else:
                print(f"  Attempt {attempt+1}: unexpected response: {pkt[:8].hex()}")

        if not identity:
            raise RuntimeError("Device did not respond after probe attempts.")

        result["identity"] = identity
        print(f"\n[ Phase 3: Identity ]")
        print(f"  Revision  : {identity['revision']}")
        print(f"  Firmware  : {identity['fw_major']}.{identity['fw_minor']}")
        print(f"  Interfaces: {identity['n_ifaces']}")

        # --- Phase 4: Channel configuration ---
        print(f"\n[ Phase 4: Channel configuration ]")
        write_cmd(dev, CMD_CFG_0, "CMD_CFG_0")
        write_cmd(dev, CMD_CFG_1, "CMD_CFG_1")
        ch_pkts = reader.drain("ch_config", max_quiet=DRAIN_QUIET)
        print(f"  Got {len(ch_pkts)} channel config response(s).")
        for p in ch_pkts[:4]:
            print(f"    hdr={p[:8].hex()}  counter={p[3]:#04x}" if len(p) >= 4 else f"    {p.hex()}")
        result["ch_responses"] = len(ch_pkts)

        # --- Phase 5: FPGA configuration ---
        print(f"\n[ Phase 5: FPGA configuration ]")
        reader.set_read_size(2048)
        write_cmd(dev, CMD_FPGA, "CMD_FPGA")

        # Drain until we find the capability response — stop immediately after
        # to avoid waiting through a flood of stale capture-data packets.
        cap = {}
        fpga_pkts = []
        quiet = 0
        while quiet < DRAIN_QUIET:
            data, status = reader.read_one(timeout_s=READ_TIMEOUT / 1000 + 0.05)
            if status == "data":
                quiet = 0
                fpga_pkts.append(data)
                _log_rx("fpga", data)
                if not cap:
                    cap = parse_capability(data)
                    if cap:
                        break  # got what we need — don't drain the whole flood
            else:
                quiet += 1
        result["capability"] = cap
        if cap:
            print(f"  Item count : {cap['item_count']}")
            print(f"  FW tag     : {cap['fw_tag']!r}")

        # Flush remaining blocks after capability echo.
        # On a fresh device: ≤5 leftover 512B blocks from the 2048B response.
        # On a device that was previously armed (FPGA state persists across USB replug after
        # SIGKILL), CMD_FPGA triggers the arm_status cycle (0d→ff→01→0a) early.
        # IMPORTANT: break as soon as cycling is detected — do NOT exhaust the full cycle.
        # STOP must arrive while the device is still cycling (mid-stream) so it reaches the
        # same state as ATK's STOP (which was sent mid-streaming). Exhausting the cycle first
        # leaves the device in a dead state where STOP+second-session no longer works.
        leftover = []
        quiet = 0
        while quiet < DRAIN_QUIET:
            data, status = reader.read_one(timeout_s=READ_TIMEOUT / 1000 + 0.05)
            if status == "data":
                quiet = 0
                leftover.append(data)
                _log_rx("fpga_tail", data)
                if len(leftover) > 5:
                    break  # cycling detected — stop here, send STOP while device still cycles
            else:
                quiet += 1

        already_armed = len(leftover) > 5
        if leftover:
            print(f"  FPGA tail  : {len(leftover)} block(s)  already_armed={already_armed}")

        if already_armed:
            # Device FPGA state persisted across USB replug (ATK was SIGKILL'd without
            # sending STOP). CMD_FPGA triggered the arm_status cycle early.
            # Replicate ATK's second-session sequence (observed in atk_live_capture.pcapng):
            #   STOP → CMD_START_A(0x37) → 1.7s → CMD_CFG_1 → PARAM_EF + C9 + TYPE_18 → CMD_START_B(0x00)
            print(f"\n[ Phase 6+7: Device pre-armed — using second-session sequence ]")
            reader.set_read_size(16384)
            write_cmd(dev, CMD_STOP, "CMD_STOP")
            stop_pkts = reader.drain("stop", max_quiet=DRAIN_QUIET)
            print(f"  STOP drain : {len(stop_pkts)} packet(s)")

            reader.set_read_size(512)
            write_cmd(dev, CMD_START_A, "CMD_START_A")
            time.sleep(1.72)  # ATK waits ~1.72s between CMD_START_A and CMD_CFG_1

            write_cmd(dev, CMD_CFG_1, "CMD_CFG_1")
            reader.drain("arm_status2", max_quiet=DRAIN_QUIET)
            write_cmd(dev, CMD_PARAM_EF, "CMD_PARAM_EF")
            write_cmd(dev, CMD_PARAM_C9, "CMD_PARAM_C9")
            write_cmd(dev, CMD_TYPE_18, "CMD_TYPE_18")
            time.sleep(0.030)  # ~30ms gap before CMD_START_B in ATK capture
            write_cmd(dev, CMD_START, "CMD_START")  # CMD_START_B: byte[8]=0x00

            accepted = False
            cap_echo = False
            quiet = 0
            while quiet < DRAIN_QUIET:
                data, status = reader.read_one(timeout_s=READ_TIMEOUT / 1000 + 0.05)
                if status == "data":
                    quiet = 0
                    _log_rx("start2", data)
                    if parse_capability(data):
                        accepted = True
                        cap_echo = True
                        break
                    elif len(data) >= 2 and data[0] == 0x0A and data[1] == 0x87:
                        accepted = True
                else:
                    quiet += 1

            result["accepted"] = accepted
            print(f"  Accepted   : {accepted}  (cap_echo={cap_echo})")
            if not accepted:
                raise RuntimeError("CMD_START (second session) not accepted.")

            # The second-session sequence only returns the device to idle — ATK still
            # sends the Phase 7 CFG_1 → 0x11 → 0x12 trigger to start a new capture.
            if arm:
                arm_stream(dev, reader)
                result["armed"] = True

        else:
            # Fresh device — normal Phase 6 + Phase 7 sequence.
            # ATK waits ~300ms between CMD_FPGA capability and CMD_PARAM_EF.
            time.sleep(0.30)

            # --- Phase 6: Capture parameters + start ---
            print(f"\n[ Phase 6: Capture parameters ]")
            write_cmd(dev, CMD_PARAM_EF, "CMD_PARAM_EF")
            write_cmd(dev, CMD_PARAM_C9, "CMD_PARAM_C9")

            write_cmd(dev, CMD_START, "CMD_START")
            # Drain: wait for capability echo (0a 02) or channel ACK (0a 87)
            accepted = False
            cap_echo = False
            quiet = 0
            while quiet < DRAIN_QUIET:
                data, status = reader.read_one(timeout_s=READ_TIMEOUT / 1000 + 0.05)
                if status == "data":
                    quiet = 0
                    _log_rx("start", data)
                    if parse_capability(data):
                        accepted = True
                        cap_echo = True
                        break
                    elif len(data) >= 2 and data[0] == 0x0A and data[1] == 0x87:
                        accepted = True
                else:
                    quiet += 1

            result["accepted"] = accepted
            print(f"  Accepted   : {accepted}  (cap_echo={cap_echo})")

            if not accepted:
                raise RuntimeError("CMD_START not accepted.")

            if arm:
                arm_stream(dev, reader)
                result["armed"] = True

    finally:
        if keep_reader:
            result["reader"] = reader
        else:
            reader.request_stop()
            reader.join(timeout=2)

    return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    try:
        lsmod = subprocess.run(['lsmod'], capture_output=True, text=True).stdout
        if 'usbmon' in lsmod:
            print("WARNING: usbmon loaded — Wireshark may steal IN packets.")
            ans = input("         Press Enter to continue, 'u' to unload usbmon, or 's' to stop: ").strip().lower()
            if ans == 's':
                print("Aborted.")
                sys.exit(0)
            elif ans == 'u':
                r = subprocess.run(['sudo', 'rmmod', 'usbmon'], capture_output=True, text=True)
                if r.returncode == 0:
                    print("  usbmon unloaded.")
                else:
                    print(f"  Failed to unload usbmon: {r.stderr.strip()}")
                    sys.exit(1)
    except Exception:
        pass

    no_wait = "--no-wait" in sys.argv
    try:
        dev = get_connected_device() if no_wait else wait_for_device()
    except RuntimeError as e:
        print(f"ERROR: {e}")
        sys.exit(1)
    dev = open_device(dev, gentle=no_wait)

    print(f"\n{'='*60}")
    print(f"  Connected : {datetime.now().isoformat()}")
    print(f"  EP OUT    : {EP_OUT:#04x}  BULK")
    print(f"  EP IN     : {EP_IN:#04x}  BULK")
    print(f"{'='*60}\n")

    t0 = time.monotonic()
    try:
        result = boot(dev)
    except RuntimeError as e:
        print(f"\nBoot failed: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n[interrupted]")
    except usb.core.USBError as e:
        print(f"\nUSB error: {e}")
        sys.exit(1)
    finally:
        try:
            usb.util.release_interface(dev, 0)
            usb.util.dispose_resources(dev)
        except Exception:
            pass
        print("\nDevice released.")

    elapsed = time.monotonic() - t0
    print(f"\n{'='*60}")
    print(f"  Boot complete in {elapsed:.3f}s")
    print(f"  Identity   : {result.get('identity', {})}")
    print(f"  Capability : {result.get('capability', {})}")
    print(f"  Accepted   : {result.get('accepted')}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
