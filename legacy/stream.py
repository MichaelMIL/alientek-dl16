"""
stream.py — high-throughput capture from the ATK Logic Analyzer using libusb async I/O.

Why: ATK keeps ~30 × 16KB IN URBs queued while streaming. With one synchronous
read at a time (pyusb Reader thread) the device stopped after ~48KB — most likely
its FIFO overflows in the gaps between reads and it aborts the capture.

Flow:
  1. ATK launch → SIGKILL (FPGA init)            [capture.launch_atk]
  2. boot.boot(arm=False) via pyusb              [Phases 2-6, incl. second-session path]
  3. release pyusb, reopen with usb1
  4. Phase 7: CFG_1 → status readback → 0x11 → queue N async 16KB reads → 0x12
  5. stream for --seconds, then STOP (0x15) and drain
  6. save raw stream, report frame structure

Stream format (from atk_live_capture.pcapng): 2048-byte frames, each four 512-byte
sectors; every sector starts with a 2-byte LE word:
  sector0 = frame type (0x040a first, 0x010a data, 0x060a end/idle)
  sector1 = 0x07f2 (2034 — probably payload length) on data frames
  sector2 = frame sequence number
  sector3 = ? (often 0)

Usage:
  python3 stream.py [--seconds 1.0] [--urbs 32] [--out capture_stream.bin] [--no-atk]
"""

import argparse, os, signal, struct, sys, time
from collections import Counter

import usb1
import usb.util

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boot
import capture

XFER_SIZE = 16384
FRAME     = 2048
SECTOR    = 512


def open_usb1(ctx: usb1.USBContext) -> usb1.USBDeviceHandle:
    h = ctx.openByVendorIDAndProductID(boot.VENDOR_ID, boot.PRODUCT_ID,
                                       skip_on_error=True)
    if h is None:
        raise RuntimeError("usb1: device not found / cannot open")
    try:
        if h.kernelDriverActive(0):
            h.detachKernelDriver(0)
    except usb1.USBError:
        pass
    h.claimInterface(0)
    return h


def read_some(h, size=512, timeout_ms=100, max_quiet=3) -> list[bytes]:
    """Synchronous reads until max_quiet consecutive timeouts."""
    out, quiet = [], 0
    while quiet < max_quiet:
        try:
            d = h.bulkRead(boot.EP_IN, size, timeout=timeout_ms)
            if d:
                out.append(bytes(d)); quiet = 0
            else:
                quiet += 1
        except usb1.USBErrorTimeout:
            quiet += 1
    return out


def write(h, payload: bytes, name: str):
    n = h.bulkWrite(boot.EP_OUT, payload, timeout=boot.WRITE_TIMEOUT)
    print(f"  TX {name:<16}  {n:4d}B  hdr={payload[:8].hex()}")


class Streamer:
    def __init__(self, ctx, h, n_urbs: int):
        self.ctx, self.h = ctx, h
        self.chunks: list[bytes] = []
        self.nbytes = 0
        self.errors = Counter()
        self.resubmit = True
        self.pending = 0
        self.xfers = []
        for _ in range(n_urbs):
            t = h.getTransfer()
            t.setBulk(boot.EP_IN, XFER_SIZE, callback=self._cb, timeout=0)
            self.xfers.append(t)

    def _cb(self, t):
        st = t.getStatus()
        if st == usb1.TRANSFER_COMPLETED:
            n = t.getActualLength()
            if n:
                self.chunks.append(bytes(t.getBuffer()[:n]))
                self.nbytes += n
        elif st != usb1.TRANSFER_CANCELLED:
            self.errors[st] += 1
        if self.resubmit and st in (usb1.TRANSFER_COMPLETED, usb1.TRANSFER_TIMED_OUT):
            t.submit()
        else:
            self.pending -= 1

    def submit_all(self):
        for t in self.xfers:
            t.submit()
        self.pending = len(self.xfers)

    def pump(self, seconds: float):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.ctx.handleEventsTimeout(tv=0.05)

    def pump_until_quiet(self, quiet_s=0.5, max_s=5.0):
        end = time.monotonic() + max_s
        last_n, last_t = self.nbytes, time.monotonic()
        while time.monotonic() < end:
            self.ctx.handleEventsTimeout(tv=0.05)
            if self.nbytes != last_n:
                last_n, last_t = self.nbytes, time.monotonic()
            elif time.monotonic() - last_t > quiet_s:
                break

    def cancel_all(self):
        self.resubmit = False
        for t in self.xfers:
            try:
                t.cancel()
            except usb1.USBError:
                pass
        end = time.monotonic() + 2
        while self.pending > 0 and time.monotonic() < end:
            self.ctx.handleEventsTimeout(tv=0.05)


def analyze(raw: bytes):
    n = len(raw) // FRAME
    print(f"\n[ Stream analysis ]  {len(raw)} bytes = {n} frames of 2048B"
          + (f" (+{len(raw) % FRAME} B tail)" if len(raw) % FRAME else ""))
    types, lens, seqs = Counter(), Counter(), []
    for i in range(n):
        f = raw[i*FRAME:(i+1)*FRAME]
        w = [struct.unpack_from("<H", f, k*SECTOR)[0] for k in range(4)]
        types[w[0]] += 1
        if w[0] == 0x010a:
            lens[w[1]] += 1
            seqs.append(w[2])
    print("  frame types :", {hex(k): v for k, v in types.most_common()})
    print("  data len w1 :", {hex(k): v for k, v in lens.most_common(4)})
    if seqs:
        gaps = sum(1 for a, b in zip(seqs, seqs[1:]) if (b - a) & 0xFFFF != 1)
        print(f"  data seq    : first={seqs[0]} last={seqs[-1]} count={len(seqs)} "
              f"discontinuities={gaps}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=1.0)
    ap.add_argument("--urbs", type=int, default=32)
    ap.add_argument("--out", default="capture_stream.bin")
    ap.add_argument("--no-atk", action="store_true",
                    help="skip launching/killing ATK (device already initialised)")
    args = ap.parse_args()

    if not args.no_atk:
        print("[ Step 1: Init via ATK-Logic ]")
        proc = capture.launch_atk()
        if not proc:
            sys.exit("ERROR: ATK-Logic failed to connect device.")
        os.kill(proc.pid, signal.SIGKILL); proc.wait()
        print("  ATK killed.\n"); time.sleep(0.3)

    print("[ Step 2: Boot (pyusb) ]")
    dev = boot.open_device(boot.get_connected_device(), gentle=True)
    res = boot.boot(dev, keep_reader=False, arm=False)
    if not res.get("accepted"):
        sys.exit("ERROR: CMD_START not accepted.")
    usb.util.release_interface(dev, 0)
    usb.util.dispose_resources(dev)

    print("\n[ Step 3: Phase 7 + stream (usb1 async) ]")
    with usb1.USBContext() as ctx:
        h = open_usb1(ctx)
        try:
            time.sleep(2.5)  # ATK: ~2.5s between CMD_START and Start-click CFG_1
            write(h, boot.CMD_CFG_1, "CMD_CFG_1")
            st = read_some(h, 512, timeout_ms=100, max_quiet=2)
            print(f"  arm status  : {len(st)} pkt  " + " ".join(p[:4].hex() for p in st[:12]))
            time.sleep(0.22)
            write(h, boot.CMD_SAMPLE_RATE, "CMD_SAMPLE_RATE")
            s = Streamer(ctx, h, args.urbs)
            s.submit_all()
            time.sleep(0.066)
            t0 = time.monotonic()
            write(h, boot.CMD_TRIGGER_CFG, "CMD_TRIGGER_CFG")
            s.pump(args.seconds)
            dt = time.monotonic() - t0
            got = s.nbytes
            print(f"  streamed    : {got} B in {dt:.2f}s = {got/dt/1e6:.1f} MB/s "
                  f"({len(s.chunks)} transfers)  errors={dict(s.errors)}")
            write(h, boot.CMD_STOP, "CMD_STOP")
            s.pump_until_quiet()
            print(f"  after STOP  : +{s.nbytes - got} B")
            s.cancel_all()
        finally:
            try:
                h.releaseInterface(0)
            except usb1.USBError:
                pass
            h.close()

    raw = b"".join(s.chunks)
    with open(args.out, "wb") as f:
        f.write(raw)
    print(f"  saved {len(raw)} B → {args.out}")
    analyze(raw)


if __name__ == "__main__":
    main()
