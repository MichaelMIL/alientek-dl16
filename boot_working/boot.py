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

# Phase 5 — 2048-byte FPGA config (four values at 512-byte boundaries)
CMD_FPGA = (
    bytes([0x00, 0x00, 0x0A, 0x10]) + bytes(508) +  # block 0: value 0x0A10
    bytes([0x00, 0x00, 0x01, 0x0B]) + bytes(508) +  # block 1: value 0x010B = 267
    bytes([0x00, 0x00, 0x38, 0xDD]) + bytes(508) +  # block 2: value 0x38DD = 14557
    bytes([0x00, 0x00, 0x3A, 0xC2]) + bytes(508)    # block 3: value 0x3AC2 = 15042
)

# Phase 6 — 2048-byte capture parameters (fire-and-forget)
CMD_PARAM_EF = _pad(bytes([0x00, 0x00, 0x0A, 0x17, 0xEF]), 2048)
CMD_PARAM_C9 = _pad(bytes([0x00, 0x00, 0x0A, 0x17, 0xC9]), 2048)

# Phase 6 — 510-byte start capture (byte[8] is session-dependent: 0xF0 or 0xE0)
def cmd_start(trigger_mode: int = 0xF0) -> bytes:
    header = bytes([0x0A, 0x87, 0x00, 0x0B, 0x00, 0x00, 0x00, 0x00, trigger_mode,
                    0x00, 0x00, 0x01, 0x00, 0x08, 0x00, 0x00])
    return _pad(header, 510)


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

    def drain(self, label: str, max_quiet: int = DRAIN_QUIET) -> list[bytes]:
        """Collect packets until max_quiet consecutive non-data events. Returns list of payloads."""
        packets, quiet = [], 0
        while quiet < max_quiet:
            data, status = self.read_one(timeout_s=READ_TIMEOUT / 1000 + 0.05)
            if status == "data":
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

def boot(dev: usb.core.Device) -> dict:
    """
    Run the full 6-phase boot sequence.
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
        stale = reader.drain("pre-drain", max_quiet=DRAIN_QUIET)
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

        # --- Drain any residual data packets before Phase 6 ---
        residual = reader.drain("residual", max_quiet=DRAIN_QUIET)
        if residual:
            print(f"  Drained {len(residual)} residual packet(s) before Phase 6.\n")

        # --- Phase 6: Capture parameters + start ---
        print(f"\n[ Phase 6: Capture parameters ]")
        write_cmd(dev, CMD_PARAM_EF, "CMD_PARAM_EF")
        write_cmd(dev, CMD_PARAM_C9, "CMD_PARAM_C9")
        # No IN read between param writes — fire and forget

        write_cmd(dev, cmd_start(), "CMD_START")
        final_pkts = reader.drain("start", max_quiet=DRAIN_QUIET)

        def is_accepted(p: bytes) -> bool:
            if parse_capability(p):
                return True
            # channel-level ACK: 0A 87 XX YY — device acknowledged CMD_START
            return len(p) >= 2 and p[0] == 0x0A and p[1] == 0x87

        accepted = any(is_accepted(p) for p in final_pkts)
        result["accepted"] = accepted
        print(f"  Accepted   : {accepted}")

    finally:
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
