"""
USB Device Simulator — 0x1a86:0xffcc  (bus=3, device=15)
=========================================================
Replays the EXACT host-side communication captured in test.json.

Protocol (from capture analysis):
  ep 0x02  OUT  Interrupt  — host writes commands to device
  ep 0x81  IN   Interrupt  — device streams data back to host

Sequence observed:
  1. Write command to ep 0x02
  2. Keep reading ep 0x81 until the stream goes quiet (timeout)
  3. Repeat for each command
  4. After all commands, continue draining ep 0x81

All 5 command payloads are embedded verbatim from the capture.
"""

import usb.core
import usb.util
import time
import sys
from datetime import datetime

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

VENDOR_ID   = 0x1a86
PRODUCT_ID  = 0xffcc
EP_OUT      = 0x02   # host  -> device  (commands)
EP_IN       = 0x81   # device -> host   (data stream)
READ_SIZE   = 512    # bytes per interrupt IN read
TIMEOUT_MS  = 200    # ms — short so we notice when stream goes quiet
DRAIN_READS = 20     # consecutive timeouts before we consider stream done


# ---------------------------------------------------------------------------
# Command payloads — verbatim from capture (frames 2149/2175/2206/3100/5119)
# ---------------------------------------------------------------------------

def _h(s: str) -> bytes:
    """Parse a colon-hex or space-separated hex string into bytes."""
    return bytes(int(b, 16) for b in s.replace(" ", ":").split(":") if b)


COMMANDS = [
    # ---- Frame 2149  (510 bytes) — opens the stream ----
    {
        "name": "CMD_START (frame 2149, 510 B)",
        "payload": _h(
            "0a:87:01:0b:0e:7f:00:00:00:80:17:06:0e:7f:00:00:60:45:45:a1:fe:7f:00:00:a5:d1:29:36:0e:7f:00:00"
            ":80:89:97:06:0e:7f:00:00:00:00:00:00:03:00:00:00:00:10:80:00:00:00:00:00:00:10:00:00:00:00:00:00"
            ":00:80:17:06:0e:7f:00:00:00:10:80:00:00:00:00:00:80:45:45:a1:fe:7f:00:00:00:11:00:00:00:00:00:00"
            ":90:b7:1c:4b:e4:58:00:00:00:3a:ab:36:0e:7f:00:00:c8:6b:16:00:00:00:00:00:a0:45:45:a1:fe:7f:00:00"
            ":dc:8d:25:00:00:00:00:01:00:00:00:00:00:00:00:00:07:00:00:00:00:00:00:00:06:00:00:00:00:00:00:00"
            ":c0:7e:13:4a:e4:58:00:00:e1:5a:b8:36:0e:7f:00:00:10:45:45:a1:fe:7f:00:00:8f:00:00:00:00:00:00:00"
            ":c0:7e:13:4a:e4:58:00:00:c8:2b:d3:98:9d:01:00:00:8f:00:00:00:00:00:00:00:8f:c8:2b:d3:98:9d:01:00"
            ":8f:00:00:00:00:00:00:00:96:2d:ab:36:0e:7f:00:00:d0:45:45:a1:fe:7f:00:00:80:b7:1c:4b:e4:58:00:00"
            ":88:37:1f:37:0e:7f:00:00:50:18:dc:45:e4:58:00:00:90:45:45:a1:fe:7f:00:00:01:00:00:00:00:00:00:00"
            ":60:48:45:a1:fe:7f:00:00:08:d8:c9:36:0e:7f:00:00:c0:7e:13:4a:e4:58:00:00:60:d1:1a:4b:e4:58:00:00"
            ":80:b7:1c:4b:e4:58:00:00:52:f9:cc:36:0e:7f:00:00:3f:45:45:a1:fe:7f:00:00:28:c1:07:4a:e4:58:00:00"
            ":20:36:19:4b:e4:58:00:00:20:36:19:4b:e4:58:00:00:90:45:45:a1:fe:7f:00:00:20:36:19:4b:e4:58:00:00"
            ":00:00:00:00:00:00:00:00:28:62:75:49:e4:58:00:00:f0:f4:00:98:0d:7f:00:00:f0:5d:b4:36:0e:7f:00:00"
            ":00:00:00:00:00:00:00:00:c7:a0:b6:20:e4:58:00:00:f0:f4:00:98:0d:7f:00:00:a0:02:03:14:0e:7f:00:00"
            ":d0:e6:f1:45:e4:58:00:00:9a:7a:b6:20:e4:58:00:00:80:61:75:49:e4:58:00:00:a0:02:03:14:0e:7f:00:00"
            ":d0:e6:f1:45:e4:58:00:00:70:48:45:a1:fe:7f:00:00:10:47:45:a1:fe:7f:00:00:90:46:0e:14:0e:7f"
        ),
    },
    # ---- Frame 2175  (2048 bytes) ----
    {
        "name": "CMD_2     (frame 2175, 2048 B)",
        "payload": _h("00:00:0a:11:98:00:0b:d0") + bytes(2040),
    },
    # ---- Frame 2206  (2048 bytes) — triggers large data burst ----
    {
        "name": "CMD_3     (frame 2206, 2048 B)",
        "payload": _h("00:00:0a:12:ff:ff:b5:6e") + bytes(2040),
    },
    # ---- Frame 3100  (2048 bytes) ----
    {
        "name": "CMD_4     (frame 3100, 2048 B)",
        "payload": _h("00:00:0a:15:00:00:00:00") + bytes(2040),
    },
    # ---- Frame 5119  (510 bytes) — stops the stream ----
    {
        "name": "CMD_STOP  (frame 5119, 510 B)",
        "payload": _h(
            "0a:87:00:0b:00:00:00:00:90:42:00:00:00:00:00:00:40:46:45:a1:fe:7f:00:00:08:00:00:00:00:00:00:00"
            ":30:46:45:a1:fe:7f:00:00:5e:84:b4:36:0e:7f:00:00:e8:18:c4:49:e4:58:00:00:b4:33:e5:35:0e:7f:00:00"
            ":00:01:00:00:04:00:00:00:40:46:45:a1:fe:7f:00:00:6e:00:61:00:6d:00:65:00:62:00:6c:00:65:00:5f:00"
            ":44:00:74:00:72:00:00:00:37:00:00:00:00:00:00:00:30:4b:45:a1:fe:7f:00:00:a0:04:52:48:e4:58:00:00"
            ":10:3e:4c:48:e4:58:00:00:90:04:52:48:e4:58:00:00:50:18:dc:45:e4:58:00:00:c6:45:86:37:0e:7f:00:00"
            ":00:00:00:00:00:00:00:00:50:18:dc:45:e4:58:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00"
            ":80:c4:be:49:e4:58:00:00:48:39:e5:35:0e:7f:00:00:c8:46:45:a1:fe:7f:00:00:6f:89:cc:36:0d:00:00:00"
            ":c0:18:c4:49:e4:58:00:00:d0:47:45:a1:fe:7f:00:00:60:87:71:49:e4:58:00:00:2c:61:cd:36:0e:7f:00:00"
            ":f8:46:45:a1:fe:7f:00:00:37:00:00:00:00:00:00:00:10:48:45:a1:fe:7f:00:00:6f:89:cc:36:0e:7f:00:00"
            ":10:3e:4c:48:e4:58:00:00:37:00:00:00:00:00:00:00:10:48:45:a1:fe:7f:00:00:69:5c:cd:36:0e:7f:00:00"
            ":03:00:00:00:08:00:00:00:1d:00:00:00:00:00:00:00:20:4b:45:a1:fe:7f:00:00:60:27:f1:45:e4:58:00:00"
            ":00:28:f1:45:e4:58:00:00:50:27:f1:45:e4:58:00:00:50:18:dc:45:e4:58:00:00:c6:45:86:37:0e:7f:00:00"
            ":00:00:00:00:00:00:00:00:28:62:75:49:e4:58:00:00:f0:f4:00:98:0d:7f:00:00:f0:5d:b4:36:0e:7f:00:00"
            ":00:00:00:00:00:00:00:00:c7:a0:b6:20:e4:58:00:00:f0:f4:00:98:0d:7f:00:00:a0:02:03:14:0e:7f:00:00"
            ":d0:e6:f1:45:e4:58:00:00:9a:7a:b6:20:e4:58:00:00:80:61:75:49:e4:58:00:00:01:00:00:00:00:00:00:00"
            ":18:48:45:a1:fe:7f:00:00:70:4b:45:a1:fe:7f:00:00:80:61:75:49:e4:58:00:00:70:4b:45:a1:fe:7f"
        ),
    },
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
        lines.append(f"  {off:04x}  {h:<{cols*3}}  {a}")
    return "\n".join(lines)


def open_device() -> usb.core.Device:
    dev = usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID)
    if dev is None:
        raise RuntimeError(
            f"Device {VENDOR_ID:#06x}:{PRODUCT_ID:#06x} not found. Is it plugged in?"
        )
    cfg = dev.get_active_configuration()
    for iface in range(cfg.bNumInterfaces):
        try:
            if dev.is_kernel_driver_active(iface):
                print(f"  Detaching kernel driver from interface {iface}...")
                dev.detach_kernel_driver(iface)
        except usb.core.USBError:
            pass
    dev.set_configuration()
    usb.util.claim_interface(dev, 0)
    return dev


def drain(dev: usb.core.Device, label: str, log: list) -> int:
    """Read EP_IN until DRAIN_READS consecutive timeouts. Returns packet count."""
    received, quiet = 0, 0
    while quiet < DRAIN_READS:
        try:
            raw  = dev.read(EP_IN, READ_SIZE, timeout=TIMEOUT_MS)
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
            print(f"    [rx {entry['index']:>4}] len={len(data):>5}  "
                  f"first8={data[:8].hex()}")
        except usb.core.USBTimeoutError:
            quiet += 1
        except usb.core.USBError as e:
            print(f"    [USBError] {e}")
            break
    return received


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print("Opening USB device...")
    try:
        dev = open_device()
    except RuntimeError as e:
        print(f"ERROR: {e}")
        sys.exit(1)

    log: list[dict] = []
    t0 = time.monotonic()

    print(f"\n{'='*60}")
    print(f"  Session : {datetime.now().isoformat()}")
    print(f"  Device  : {VENDOR_ID:#06x}:{PRODUCT_ID:#06x}")
    print(f"  EP OUT  : {EP_OUT:#04x}  (commands  -> device)")
    print(f"  EP IN   : {EP_IN:#04x}  (data      <- device)")
    print(f"{'='*60}\n")

    try:
        # Phase 0 — drain any stale data
        print("Phase 0: draining stale ep 0x81 data...")
        n = drain(dev, "pre-drain", log)
        print(f"  -> {n} stale packet(s)\n")

        # Phase 1 — send each command, then collect responses
        for i, cmd in enumerate(COMMANDS):
            print(f"Phase {i+1}: {cmd['name']}")
            try:
                written = dev.write(EP_OUT, cmd["payload"], timeout=2000)
                print(f"  -> wrote {written} bytes to ep {EP_OUT:#04x}")
            except usb.core.USBError as e:
                print(f"  -> WRITE FAILED: {e}")
                continue

            n = drain(dev, cmd["name"], log)
            print(f"  -> received {n} response packet(s)\n")

        # Phase 2 — final drain
        print("Phase 2: final drain...")
        n = drain(dev, "post-drain", log)
        print(f"  -> {n} trailing packet(s)\n")

    except KeyboardInterrupt:
        print("\n[interrupted]")
    finally:
        usb.util.release_interface(dev, 0)
        usb.util.dispose_resources(dev)
        print("Device released.")

    # Summary & save
    elapsed    = time.monotonic() - t0
    total_pkts = len(log)
    total_bytes = sum(len(p["data"]) for p in log)

    print(f"\n{'='*60}")
    print(f"  Packets received : {total_pkts}")
    print(f"  Bytes received   : {total_bytes}")
    print(f"  Elapsed          : {elapsed:.3f}s")
    print(f"{'='*60}")

    if log:
        # Save raw binary (concatenated payloads)
        with open("captured_data.bin", "wb") as f:
            for p in log:
                f.write(p["data"])
        print("\nRaw bytes  -> captured_data.bin")

        # Save human-readable hex dump
        with open("captured_data.txt", "w") as f:
            f.write(f"# USB capture {log[0]['timestamp']}\n")
            f.write(f"# {VENDOR_ID:#06x}:{PRODUCT_ID:#06x}  ep_out={EP_OUT:#04x}  ep_in={EP_IN:#04x}\n\n")
            for p in log:
                f.write(f"[{p['index']:>4}]  {p['timestamp']}  "
                        f"context={p['context']}  len={len(p['data'])}\n")
                f.write(hex_dump(p["data"]) + "\n\n")
        print("Hex dump   -> captured_data.txt")


if __name__ == "__main__":
    main()