"""
USB Connection Script — ATK Logic Analyzer
Device  : 0x1a86:0xffcc  "ATK-Logic-Analyzer"
Capture : test_start.json  (bus=3, device=18)

ROOT CAUSE OF PREVIOUS FAILURES
================================
All writes timed out (errno 110) and all reads returned -2 (ENOENT/pipe error)
because the previous script used INTERRUPT transfer URBs (xfer=0x03), but the
device descriptor declares BULK endpoints (bmAttributes=0x02):

  Frame 6 ENDPOINT DESCRIPTOR:
    usb.bEndpointAddress = 0x81   (IN)
    usb.bmAttributes     = 0x02   ← BULK, not interrupt!
    usb.wMaxPacketSize   = 512

The Linux USB stack rejects URBs whose transfer type doesn't match the endpoint
descriptor → all writes stall with ENOENT, all reads return -2 immediately.

FIX: use dev.write() / dev.read() via pyusb's Endpoint objects, which
automatically use the correct transfer type from the descriptor.
Alternatively, pyusb bulk_read/bulk_write are used explicitly.

PROTOCOL (from test_start.json)
================================
Enumeration (frames 1–6): GET_DESCRIPTOR Device/Config → handled by pyusb
SET_CONFIGURATION 1       (frame 7641)               → dev.set_configuration()

Phase 0 — pre-read loop on ep 0x81  (frames 7643–7674)
  Host submits 16 reads; device replies -2 (not ready) until first write.

Phase 1 — command writes to ep 0x02  (frames 7675–7690)
  Write 1 : CMD_INIT    510 B   0a:81:0b:00  (frame 7675)
  Write 2 : CMD_START   510 B   0a:81:0b:00+07 flag (frame 7677)
  Write 3 : CMD_CFG_0   510 B   0a:87:00:0b  (frame 7679)
  Write 4 : CMD_CFG_1   510 B   0a:87:01:0b  (frame 7681)
  Write 5 : CMD_STREAM 2048 B   00:00:0a:10  (frame 7683)
  Write 6 : CMD_SET_EF 2048 B   00:00:0a:17:ef (frame 7685)
  Write 7 : CMD_SET_C9 2048 B   00:00:0a:17:c9 (frame 7687)
  Write 8 : CMD_STOP    510 B   0a:87:00:0b  (frame 7689)
  → All writes acknowledged (status=0), but ep 0x81 still returns -2 in
    this capture (device not yet streaming — a subsequent trigger is needed).

Phase 2 — continued reads on ep 0x81  (frames 7691–7720)
  Device returns -2 on all reads (device was stopped, not triggered).
"""

import usb.core
import usb.util
import time
import sys
from datetime import datetime

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

VENDOR_ID  = 0x1a86
PRODUCT_ID = 0xffcc
EP_OUT     = 0x02    # BULK OUT — host writes commands
EP_IN      = 0x81    # BULK IN  — device sends data
READ_SIZE  = 512     # bytes per bulk read
WRITE_TIMEOUT = 2000 # ms
READ_TIMEOUT  = 500  # ms — short so we don't hang on empty device
DRAIN_READS   = 10   # consecutive timeouts/errors before giving up


# ---------------------------------------------------------------------------
# Command payloads — verbatim from test_start.json
# ---------------------------------------------------------------------------

def _h(s: str) -> bytes:
    return bytes(int(b, 16) for b in s.split(":") if b)


# Frame 7675 — 510 bytes — first command
CMD_INIT = _h(
    "0a:81:0b:00:00:00:00:00:00:00:00:00:00:00:00:00:50:86:04:86:e9:64:00:00:50:8e:00:c4:56:7b:00:00"
    ":b8:8d:00:c4:56:7b:00:00:70:da:07:86:e9:64:00:00:01:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00"
) + bytes(510 - 64)

# Frame 7677 — 510 bytes — second init (byte[8]=0x07)
CMD_START = _h(
    "0a:81:0b:00:00:00:00:00:07:00:00:00:00:00:00:00:01:00:00:00:00:00:00:00:31:60:b8:5d:57:7b:00:00"
) + bytes(510 - 32)

# Frame 7679 — 510 bytes — config write 0
CMD_CFG_0 = _h(
    "0a:87:00:0b:57:7b:00:00:40:1d:03:38:57:7b:00:00:f0:d3:7f:3f:57:7b:00:00:50:d4:7f:3f:57:7b:00:00"
) + bytes(510 - 32)

# Frame 7681 — 510 bytes — config write 1
CMD_CFG_1 = _h(
    "0a:87:01:0b:57:7b:00:00:40:1d:03:38:57:7b:00:00:f0:d3:7f:3f:57:7b:00:00:50:d4:7f:3f:57:7b:00:00"
) + bytes(510 - 32)

# Frame 7683 — 2048 bytes — stream config
CMD_STREAM = _h("00:00:0a:10:00:00:00:00") + bytes(2040)

# Frame 7685 — 2048 bytes — param 0xef
CMD_SET_EF = _h("00:00:0a:17:ef:00:00:00") + bytes(2040)

# Frame 7687 — 2048 bytes — param 0xc9
CMD_SET_C9 = _h("00:00:0a:17:c9:00:00:00") + bytes(2040)

# Frame 7689 — 510 bytes — stop/final config
CMD_STOP = _h(
    "0a:87:00:0b:00:00:00:00:d0:00:00:01:00:08:00:00:90:bc:01:38:57:7b:00:00:d0:1c:03:38:57:7b:00:00"
) + bytes(510 - 32)


SEQUENCE = [
    {"name": "CMD_INIT   (frame 7675, 510 B)",  "payload": CMD_INIT,   "read_after": True},
    {"name": "CMD_START  (frame 7677, 510 B)",  "payload": CMD_START,  "read_after": True},
    {"name": "CMD_CFG_0  (frame 7679, 510 B)",  "payload": CMD_CFG_0,  "read_after": False},
    {"name": "CMD_CFG_1  (frame 7681, 510 B)",  "payload": CMD_CFG_1,  "read_after": True},
    {"name": "CMD_STREAM (frame 7683, 2048 B)", "payload": CMD_STREAM, "read_after": True},
    {"name": "CMD_SET_EF (frame 7685, 2048 B)", "payload": CMD_SET_EF, "read_after": False},
    {"name": "CMD_SET_C9 (frame 7687, 2048 B)", "payload": CMD_SET_C9, "read_after": True},
    {"name": "CMD_STOP   (frame 7689, 510 B)",  "payload": CMD_STOP,   "read_after": True},
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def hex_dump(data: bytes, cols: int = 16) -> str:
    lines = []
    for off in range(0, len(data), cols):
        chunk = data[off:off + cols]
        h = " ".join(f"{b:02x}" for b in chunk)
        a = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"  {off:04x}  {h:<{cols * 3}}  {a}")
    return "\n".join(lines)


def open_device() -> usb.core.Device:
    dev = usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID)
    if dev is None:
        raise RuntimeError(
            f"Device {VENDOR_ID:#06x}:{PRODUCT_ID:#06x} not found. Is it plugged in?"
        )

    # Detach kernel drivers (Linux)
    try:
        cfg = dev.get_active_configuration()
        num_ifaces = cfg.bNumInterfaces
    except usb.core.USBError:
        num_ifaces = 1

    for iface in range(num_ifaces):
        try:
            if dev.is_kernel_driver_active(iface):
                print(f"  Detaching kernel driver from interface {iface}...")
                dev.detach_kernel_driver(iface)
        except usb.core.USBError:
            pass

    # Triggers enumeration: GET_DESCRIPTOR Device/Config + SET_CONFIGURATION 1
    dev.set_configuration()
    usb.util.claim_interface(dev, 0)

    # Verify endpoint types from the descriptor
    cfg   = dev.get_active_configuration()
    iface = cfg[(0, 0)]
    print("  Endpoints found:")
    for ep in iface:
        xfer = usb.util.endpoint_type(ep.bmAttributes)
        dir_ = "IN" if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN else "OUT"
        xfer_name = {
            usb.util.ENDPOINT_TYPE_BULK: "BULK",
            usb.util.ENDPOINT_TYPE_INTR: "INTERRUPT",
            usb.util.ENDPOINT_TYPE_ISO:  "ISOCHRONOUS",
            usb.util.ENDPOINT_TYPE_CTRL: "CONTROL",
        }.get(xfer, f"?{xfer}")
        print(f"    ep {ep.bEndpointAddress:#04x}  {dir_:3}  {xfer_name}  maxPkt={ep.wMaxPacketSize}")

    return dev


def bulk_write(dev: usb.core.Device, data: bytes) -> int:
    """Write to EP_OUT using bulk transfer."""
    return dev.write(EP_OUT, data, timeout=WRITE_TIMEOUT)


def drain(dev: usb.core.Device, label: str, log: list) -> int:
    """
    Read EP_IN (bulk) until DRAIN_READS consecutive timeouts or pipe errors.
    Returns number of packets received with actual data.
    """
    received, quiet = 0, 0
    while quiet < DRAIN_READS:
        try:
            raw  = dev.read(EP_IN, READ_SIZE, timeout=READ_TIMEOUT)
            data = bytes(raw)
            entry = {
                "index"    : len(log),
                "context"  : label,
                "timestamp": datetime.now().isoformat(timespec="microseconds"),
                "data"     : data,
            }
            log.append(entry)
            received += 1
            quiet = 0
            print(f"    [rx {entry['index']:>4}]  len={len(data):>5}  "
                  f"first8={data[:8].hex()}")
        except usb.core.USBTimeoutError:
            quiet += 1
        except usb.core.USBError as e:
            # -2 = ENOENT (pipe error / device not ready) — count as quiet
            quiet += 1
            if quiet == 1:
                print(f"    [pipe error: {e}] — device not streaming yet")
    return received


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print("Opening USB device (ATK Logic Analyzer)...")
    try:
        dev = open_device()
    except RuntimeError as e:
        print(f"ERROR: {e}")
        sys.exit(1)

    log: list[dict] = []
    t0 = time.monotonic()

    print(f"\n{'='*62}")
    print(f"  Connected : {datetime.now().isoformat()}")
    print(f"  Device    : {VENDOR_ID:#06x}:{PRODUCT_ID:#06x}  ATK-Logic-Analyzer")
    print(f"  EP OUT    : {EP_OUT:#04x}  BULK  (commands  -> device)")
    print(f"  EP IN     : {EP_IN:#04x}  BULK  (data      <- device)")
    print(f"  NOTE      : endpoints are BULK, not interrupt")
    print(f"{'='*62}\n")

    try:
        # Phase 0 — pre-drain (mirrors the 16 reads host does before first write)
        # Device returns -2 here — that's expected and normal per the capture
        print("Phase 0: pre-read (device will return pipe errors until first write)...")
        n = drain(dev, "pre-drain", log)
        print(f"  -> {n} packet(s) (expect 0 — device not yet streaming)\n")

        # Phase 1 — send the connection sequence
        for i, step in enumerate(SEQUENCE):
            print(f"Step {i+1}/{len(SEQUENCE)}: {step['name']}")
            try:
                written = bulk_write(dev, step["payload"])
                print(f"  -> wrote {written} B to ep {EP_OUT:#04x} (BULK)")
            except usb.core.USBError as e:
                print(f"  -> WRITE FAILED: {e}")
                continue

            if step["read_after"]:
                n = drain(dev, step["name"], log)
                print(f"  -> received {n} packet(s)")
            else:
                print(f"  -> (no read — next command follows immediately)")
            print()

        # Phase 2 — post-drain
        print("Phase 2: post-drain...")
        n = drain(dev, "post-drain", log)
        print(f"  -> {n} trailing packet(s)\n")

    except KeyboardInterrupt:
        print("\n[interrupted] Ctrl-C received.")
    finally:
        usb.util.release_interface(dev, 0)
        usb.util.dispose_resources(dev)
        print("Device released.")

    # Summary
    elapsed     = time.monotonic() - t0
    total_bytes = sum(len(p["data"]) for p in log)

    print(f"\n{'='*62}")
    print(f"  Packets received : {len(log)}")
    print(f"  Bytes received   : {total_bytes}")
    print(f"  Elapsed          : {elapsed:.3f}s")
    print(f"{'='*62}")

    if log:
        with open("start_capture.bin", "wb") as f:
            for p in log:
                f.write(p["data"])
        print("\nRaw bytes  -> start_capture.bin")

        with open("start_capture.txt", "w") as f:
            f.write(f"# ATK Logic Analyzer capture — {log[0]['timestamp']}\n")
            f.write(f"# {VENDOR_ID:#06x}:{PRODUCT_ID:#06x}  ep_out={EP_OUT:#04x}(BULK)  ep_in={EP_IN:#04x}(BULK)\n\n")
            for p in log:
                f.write(f"[{p['index']:>4}]  {p['timestamp']}  "
                        f"context={p['context']}  len={len(p['data'])}\n")
                f.write(hex_dump(p["data"]) + "\n\n")
        print("Hex dump   -> start_capture.txt")


if __name__ == "__main__":
    main()