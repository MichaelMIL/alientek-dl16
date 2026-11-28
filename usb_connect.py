"""
ATK Logic Analyzer — Full Driver
0x1a86:0xffcc

PROTOCOL SUMMARY (reverse-engineered from Wireshark captures)
=============================================================
EP 0x02  BULK OUT  — host sends commands
EP 0x81  BULK IN   — device sends responses + sample data

CONNECTION SEQUENCE
-------------------
CMD_INIT   (0a 81 0b 00 ...)  → device ack: 0a 81 01 61 ...
CMD_START  (0a 81 0b 00 07..) → device ack: 0a 81 01 61 ...
CMD_CFG_0  (0a 87 00 0b)      → (no response, back-to-back)
CMD_CFG_1  (0a 87 01 0b)      → channel state packets

CAPTURE SEQUENCE
----------------
CMD_SAMPLERATE (00 00 0a 11 [depth_hi] [depth_lo] [rate_hi] [rate_lo])
CMD_SET_EF     (00 00 0a 17 ef ...)
CMD_SET_C9     (00 00 0a 17 c9 ...)
CMD_TRIGGER    (00 00 0a 12 [trigger] [trigger] [depth_hi] [depth_lo])
→ device streams 0a 01 data packets (16384 bytes each)

RESPONSE PACKET TYPES
---------------------
0a 81 ...  — device info/ack
0a 04 ...  — capture header (precedes sample burst)
0a 01 ...  — sample data (8-byte header + uint16 LE samples)
0a 06 ...  — channel state (repeating 0x0b 0x00 pairs)
03/ff/00 . — pre-stream idle channel frames

SAMPLE DATA FORMAT
------------------
Each 0a 01 packet: 8-byte header + N×2 bytes of samples
Each uint16 LE sample: bit 0 = CH1, bit 1 = CH2, ..., bit 7 = CH8

TIMING NOTE
-----------
The device responds within ~17µs of a write completing. A read URB must
already be queued in the kernel before the write finishes or the response
is lost. The background Reader thread keeps a URB permanently queued.

Run: python usb_connect.py  then replug the device.
"""

import usb.core
import usb.util
import usb.backend.libusb1
import struct
import threading
import queue
import time
import sys
import os
import subprocess
from datetime import datetime

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

VENDOR_ID     = 0x1a86
PRODUCT_ID    = 0xffcc
EP_OUT        = 0x02
EP_IN         = 0x81
WRITE_TIMEOUT = 3000   # ms
READ_TIMEOUT  = 200    # ms — short so reader thread stays responsive
READ_SIZE     = 16384  # bytes — capture packets are up to 16KB
DRAIN_QUIET   = 12     # consecutive quiet polls before drain() stops
NUM_CHANNELS  = 8


# ---------------------------------------------------------------------------
# Command builders
# ---------------------------------------------------------------------------

def _cmd(header_hex: str, total: int) -> bytes:
    h = bytes.fromhex(header_hex.replace(" ", ""))
    return h + bytes(total - len(h))


CMD_INIT  = _cmd("0a810b00" "00000000" "00000000" "00000000", 510)
CMD_START = _cmd("0a810b00" "00000000" "07000000" "00000000", 510)
CMD_CFG_0 = _cmd("0a87000b", 510)
CMD_CFG_1 = _cmd("0a87010b", 510)
CMD_STOP  = _cmd("0a87000b", 510)

def cmd_samplerate(rate: int = 0x0bd0, depth: int = 0x9800) -> bytes:
    hdr = bytes([0x00, 0x00, 0x0a, 0x11]) + struct.pack('>HH', depth, rate)
    return hdr + bytes(2048 - len(hdr))

def cmd_trigger(trigger: int = 0xffff, depth: int = 0x6eb5) -> bytes:
    hdr = bytes([0x00, 0x00, 0x0a, 0x12]) + struct.pack('>HH', trigger, depth)
    return hdr + bytes(2048 - len(hdr))

def cmd_set_ef() -> bytes:
    return _cmd("00000a17ef", 2048)

def cmd_set_c9() -> bytes:
    return _cmd("00000a17c9", 2048)


# ---------------------------------------------------------------------------
# Sample data decoder
# ---------------------------------------------------------------------------

class SampleDecoder:
    """Decodes raw 0a 01 packets into per-channel logic samples."""

    def __init__(self, num_channels: int = NUM_CHANNELS):
        self.num_channels = num_channels
        self.channels     = [[] for _ in range(num_channels)]
        self.total        = 0

    def feed(self, packet: bytes):
        if len(packet) < 8:
            return
        if packet[0] != 0x0a or packet[1] != 0x01:
            return
        data    = packet[8:]
        n       = len(data) // 2
        samples = struct.unpack_from('<' + 'H' * n, data, 0)
        for s in samples:
            for ch in range(self.num_channels):
                self.channels[ch].append(1 if s & (1 << ch) else 0)
        self.total += n

    def summary(self) -> str:
        lines = [f"Total samples decoded: {self.total}"]
        for i, ch in enumerate(self.channels):
            if ch:
                highs = sum(ch)
                lows  = len(ch) - highs
                duty  = 100 * highs / len(ch)
                trans = sum(1 for a, b in zip(ch, ch[1:]) if a != b)
                lines.append(
                    f"  CH{i+1}: {highs:6d} HIGH  {lows:6d} LOW  "
                    f"duty={duty:5.1f}%  transitions={trans}"
                )
        return "\n".join(lines)

    def to_csv(self, path: str, max_rows: int = 100_000):
        headers = ["sample"] + [f"CH{i+1}" for i in range(self.num_channels)]
        with open(path, "w") as f:
            f.write(",".join(headers) + "\n")
            rows = min(self.total, max_rows)
            for i in range(rows):
                row = [str(i)] + [str(self.channels[ch][i])
                                  for ch in range(self.num_channels)
                                  if i < len(self.channels[ch])]
                f.write(",".join(row) + "\n")
        print(f"  CSV written: {path}  ({rows} rows)")

    def to_vcd(self, path: str, timescale_ns: int = 1000):
        with open(path, "w") as f:
            f.write(f"$timescale {timescale_ns}ns $end\n")
            f.write("$scope module logic_analyzer $end\n")
            for i in range(self.num_channels):
                f.write(f"$var wire 1 {chr(ord('!')+i)} CH{i+1} $end\n")
            f.write("$upscope $end\n$enddefinitions $end\n$dumpvars\n")
            for i in range(self.num_channels):
                v = self.channels[i][0] if self.channels[i] else 0
                f.write(f"{v}{chr(ord('!')+i)}\n")
            f.write("$end\n")
            prev = [self.channels[ch][0] if self.channels[ch] else 0
                    for ch in range(self.num_channels)]
            for t in range(1, self.total):
                changes = []
                for ch in range(self.num_channels):
                    if t < len(self.channels[ch]):
                        v = self.channels[ch][t]
                        if v != prev[ch]:
                            changes.append(f"{v}{chr(ord('!')+ch)}")
                            prev[ch] = v
                if changes:
                    f.write(f"#{t}\n" + "\n".join(changes) + "\n")
        print(f"  VCD written: {path}")


# ---------------------------------------------------------------------------
# Background reader — keeps a read URB permanently queued in the kernel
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

    def drain(self, label: str, log: list, max_quiet: int = DRAIN_QUIET) -> int:
        received, quiet = 0, 0
        while quiet < max_quiet:
            try:
                kind, data, ts = self._q.get(timeout=READ_TIMEOUT / 1000 + 0.05)
            except queue.Empty:
                quiet += 1
                continue
            if kind == "data":
                entry = {"ts": ts, "type": f"{data[0]:02x}{data[1]:02x}" if len(data) >= 2 else "??",
                         "len": len(data), "data": data}
                log.append(entry)
                received += 1
                quiet = 0
                print(f"    RX [{label:12s}]  len={len(data):6d}  "
                      f"type=0x{data[0]:02x}{data[1]:02x}  "
                      f"first8={data[:8].hex()}")
            else:
                quiet += 1
        return received


# ---------------------------------------------------------------------------
# USB helpers
# ---------------------------------------------------------------------------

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
        print(f"  (already at {already} — unplug and replug)")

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


def open_device(dev: usb.core.Device) -> usb.core.Device:
    for iface in range(4):
        try:
            if dev.is_kernel_driver_active(iface):
                dev.detach_kernel_driver(iface)
        except usb.core.USBError:
            pass

    try:
        dev.set_configuration(1)
    except usb.core.USBError as e:
        print(f"  set_configuration: {e} (continuing)")

    usb.util.claim_interface(dev, 0)

    try:
        dev.clear_halt(EP_OUT)
        dev.clear_halt(EP_IN)
    except usb.core.USBError:
        pass

    time.sleep(0.5)
    return dev


def write_cmd(dev, payload, name=""):
    written = dev.write(EP_OUT, payload, timeout=WRITE_TIMEOUT)
    print(f"  TX {name:15s}  {written}B  header={payload[:4].hex()}")
    return written


def hex_dump(data: bytes, cols: int = 16) -> str:
    lines = []
    for off in range(0, min(len(data), 128), cols):
        chunk = data[off:off + cols]
        h = " ".join(f"{b:02x}" for b in chunk)
        a = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"  {off:04x}  {h:<{cols * 3}}  {a}")
    if len(data) > 128:
        lines.append(f"  ... ({len(data)} bytes total)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    try:
        lsmod = subprocess.run(['lsmod'], capture_output=True, text=True).stdout
        if 'usbmon' in lsmod:
            print("WARNING: usbmon loaded — Wireshark may steal IN packets.")
            print("         Close Wireshark for reliable captures.")
            input("         Press Enter to continue anyway, or Ctrl-C to abort... ")
    except Exception:
        pass

    dev = wait_for_device()
    dev = open_device(dev)

    raw_log = []
    decoder = SampleDecoder(NUM_CHANNELS)
    t0      = time.monotonic()

    print(f"\n{'='*60}")
    print(f"  Connected : {datetime.now().isoformat()}")
    print(f"  EP OUT    : {EP_OUT:#04x}  BULK")
    print(f"  EP IN     : {EP_IN:#04x}  BULK  ({READ_SIZE}B reads)")
    print(f"{'='*60}\n")

    reader = Reader(dev, read_size=512)
    reader.start()
    print("Reader thread started — URBs queued in kernel.\n")

    try:
        # --- Phase 1: Connection handshake ---
        print("[ Phase 1: Connection handshake ]")

        print("Pre-drain...")
        reader.drain("pre-drain", raw_log, max_quiet=4)

        write_cmd(dev, CMD_INIT, "CMD_INIT")
        reader.drain("INIT", raw_log)

        write_cmd(dev, CMD_START, "CMD_START")
        reader.drain("START", raw_log)

        write_cmd(dev, CMD_CFG_0, "CMD_CFG_0")
        write_cmd(dev, CMD_CFG_1, "CMD_CFG_1")
        reader.drain("CFG", raw_log)

        print("\n[ Phase 2: Capture ]")
        input("  Press Enter to start capture... ")

        reader.set_read_size(READ_SIZE)

        write_cmd(dev, cmd_samplerate(), "CMD_SAMPLERATE")
        reader.drain("SAMPLERATE", raw_log)

        write_cmd(dev, cmd_set_ef(), "CMD_SET_EF")
        write_cmd(dev, cmd_set_c9(), "CMD_SET_C9")
        write_cmd(dev, cmd_trigger(), "CMD_TRIGGER")

        print("  Streaming samples (Ctrl-C to stop)...")
        while True:
            try:
                kind, data, ts = reader._q.get(timeout=0.5)
                if kind != "data":
                    continue
                raw_log.append({"ts": ts,
                                "type": f"{data[0]:02x}{data[1]:02x}" if len(data) >= 2 else "??",
                                "len": len(data), "data": data})
                if data[0] == 0x0a and data[1] == 0x01:
                    decoder.feed(data)
                    print(f"    SAMPLE pkt  len={len(data):6d}  "
                          f"total_samples={decoder.total:8d}", end='\r')
                else:
                    print(f"    RX other    len={len(data):6d}  "
                          f"type=0x{data[0]:02x}{data[1]:02x}  "
                          f"first8={data[:8].hex()}")
            except queue.Empty:
                pass

    except KeyboardInterrupt:
        print("\n\n[ Interrupted — stopping capture ]")
    except usb.core.USBError as e:
        print(f"\nUSB error: {e}")
    finally:
        reader.request_stop()
        reader.join(timeout=2)
        try:
            write_cmd(dev, CMD_STOP, "CMD_STOP")
        except Exception:
            pass
        usb.util.release_interface(dev, 0)
        usb.util.dispose_resources(dev)
        print("Device released.")

    # --- Summary ---
    elapsed = time.monotonic() - t0
    print(f"\n{'='*60}")
    print(f"  Total packets : {len(raw_log)}")
    print(f"  Elapsed       : {elapsed:.3f}s")
    print(f"\n{decoder.summary()}")
    print(f"{'='*60}\n")

    # --- Save outputs ---
    if decoder.total > 0:
        decoder.to_csv("capture.csv")
        decoder.to_vcd("capture.vcd")
        print("\nOpen capture.vcd in GTKWave or PulseView to view waveforms.")

    with open("capture_raw.txt", "w") as f:
        f.write(f"# ATK Logic Analyzer raw capture — {datetime.now().isoformat()}\n\n")
        for i, pkt in enumerate(raw_log):
            f.write(f"[{i:>4}]  {pkt['ts']}  type=0x{pkt['type']}  len={pkt['len']}\n")
            f.write(hex_dump(pkt['data']) + "\n\n")
    print("Raw hex -> capture_raw.txt")


if __name__ == "__main__":
    main()
