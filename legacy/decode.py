"""
decode.py — split an ATK stream capture into per-channel bitstreams and decode UART.

Stream format (see memory/boot notes): 2048-byte frames, 16-bit words interleaved
round-robin across four 512-byte sectors. Header words: type, payload length, channel.
Data frames (type 0x010a) carry `len` bytes for one channel: (len-2) bytes of 1-bit
samples followed by a `00 0b` trailer.

Usage:
  python3 decode.py capture_hello.bin [--baud 115200] [--vcd out.vcd] [--sr out.sr]
"""
import argparse, struct
import numpy as np

FRAME, SECTOR, NCH = 2048, 512, 16
SAMPLE_RATE = 20e6      # Hz — measured from 115200-baud UART (173.6 samples/bit)
DEPTH       = 10_000_000  # samples/channel, = 0x989680 in the 0x11 command
# Samples are 1 bit each, LSB-first within each byte.


def split_channels(raw: bytes) -> dict[int, bytes]:
    nfr = len(raw) // FRAME
    fr = np.frombuffer(raw[:nfr * FRAME], dtype=np.uint8).reshape(nfr, 4, SECTOR)
    # word stream per frame: sector0 word0, sector1 word0, sector2 word0, sector3 word0, sector0 word1, ...
    words = fr.reshape(nfr, 4, SECTOR // 2, 2).transpose(0, 2, 1, 3).reshape(nfr, FRAME)
    typ = words[:, 0].astype(np.uint16) | (words[:, 1].astype(np.uint16) << 8)
    ln  = words[:, 2].astype(np.uint16) | (words[:, 3].astype(np.uint16) << 8)
    ch  = words[:, 4].astype(np.uint16) | (words[:, 5].astype(np.uint16) << 8)
    out = {c: [] for c in range(NCH)}
    for i in np.nonzero(typ == 0x010A)[0]:
        # payload = len bytes after the 3 header words; its last 2 bytes are a fixed
        # `00 0b` trailer (same terminator as commands), not samples
        out[int(ch[i])].append(words[i, 6:6 + int(ln[i]) - 2].tobytes())
    return {c: b"".join(v) for c, v in out.items()}


def to_bits(data: bytes, order: str) -> np.ndarray:
    return np.unpackbits(np.frombuffer(data, dtype=np.uint8),
                         bitorder="little" if order == "lsb" else "big")


def runs(bits: np.ndarray):
    edges = np.nonzero(np.diff(bits.astype(np.int8)))[0] + 1
    bounds = np.concatenate(([0], edges, [len(bits)]))
    return bits[bounds[:-1]], np.diff(bounds), bounds[:-1]


def uart_decode(bits: np.ndarray, spb: float, idle=1):
    """Decode 8N1 UART. spb = samples per bit. Returns list of (sample_index, byte)."""
    out, i, n = [], 0, len(bits)
    while i < n - int(10 * spb):
        if bits[i] == idle and bits[i + 1] != idle:      # falling edge = start bit
            s = i + 1
            if bits[int(s + spb / 2)] != idle:            # start bit still low mid-bit
                b = 0
                for k in range(8):
                    if bits[int(s + spb * (1.5 + k))] == idle:
                        b |= 1 << k
                out.append((s, b))
                i = int(s + spb * 9.5)                    # middle of stop bit
                continue
        i += 1
    return out


def write_vcd(path, chans, rate):
    """Value-change dump of all channels (open with GTKWave / PulseView)."""
    with open(path, "w") as f:
        # VCD only allows 1/10/100 of a unit; use 10 ns ticks (rate must divide 100 MHz)
        tick = int(round(1e8 / rate))
        f.write("$timescale 10 ns $end\n$scope module atk $end\n")
        ids = {c: chr(33 + c) for c in chans}
        for c in chans:
            f.write(f"$var wire 1 {ids[c]} CH{c+1:02d} $end\n")
        f.write("$upscope $end\n$enddefinitions $end\n")
        bits = {c: to_bits(d, "lsb") for c, d in chans.items()}
        ev = {}
        for c, b in bits.items():
            ev.setdefault(0, []).append(f"{b[0]}{ids[c]}")
            for t in (np.nonzero(np.diff(b.astype(np.int8)))[0] + 1):
                ev.setdefault(int(t), []).append(f"{b[t]}{ids[c]}")
        for t in sorted(ev):
            f.write(f"#{t * tick}\n" + "\n".join(ev[t]) + "\n")


def write_sr(path, chans, rate):
    """sigrok session file (srzip v2): opens in PulseView with samplerate + channel names."""
    import zipfile
    n = min(len(d) for d in chans.values()) * 8
    samples = np.zeros(n, dtype="<u2")
    for c, d in chans.items():
        samples |= to_bits(d, "lsb")[:n].astype("<u2") << c
    rate_s = f"{rate/1e6:g} MHz" if rate >= 1e6 else f"{rate/1e3:g} kHz"
    meta = ["[global]", "sigrok version=0.5.2", "", "[device 1]",
            "capturefile=logic-1", f"total probes={len(chans)}",
            f"samplerate={rate_s}", "total analog=0"]
    meta += [f"probe{c+1}=CH{c+1:02d}" for c in sorted(chans)]
    meta += ["unitsize=2", ""]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("version", "2")
        z.writestr("metadata", "\n".join(meta))
        z.writestr("logic-1-1", samples.tobytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--rate", type=float, default=SAMPLE_RATE, help="sample rate (Hz)")
    ap.add_argument("--vcd", help="also write a VCD file")
    ap.add_argument("--sr", help="also write a sigrok .sr session (best for PulseView)")
    args = ap.parse_args()

    chans = split_channels(open(args.file, "rb").read())
    chans = {c: d[:DEPTH // 8] for c, d in chans.items()}   # drop 0x55/0xAA tail padding
    n = len(chans[0]) * 8
    print(f"{n} samples/channel @ {args.rate/1e6:g} MS/s = {n/args.rate*1e3:.1f} ms")

    active = []
    for c, d in chans.items():
        b = to_bits(d, "lsb")
        nedges = int(np.count_nonzero(np.diff(b.astype(np.int8))))
        print(f"  CH{c+1:02d}  high={b.mean()*100:5.1f}%  edges={nedges}"
              + ("  <-- activity" if nedges else ""))
        if nedges:
            active.append(c)

    spb = args.rate / args.baud
    for c in active:
        bits = to_bits(chans[c], "lsb")
        idle = 1 if bits.mean() > 0.5 else 0
        dec = uart_decode(bits, spb, idle=idle)
        print(f"\n=== CH{c+1:02d} UART {args.baud} 8N1 (idle={'high' if idle else 'low'}, "
              f"{spb:.1f} samples/bit) ===")
        if not dec:
            print("  no frames"); continue
        # group bytes into messages separated by > 20 bit-times of idle
        msg, t0, last = bytearray(), dec[0][0], dec[0][0]
        for s, b in dec + [(None, None)]:
            if s is None or s - last > spb * 30:
                print(f"  t={t0/args.rate*1e3:8.3f} ms  {bytes(msg)!r}")
                if s is None: break
                msg, t0 = bytearray(), s
            msg.append(b); last = s

    if args.vcd:
        write_vcd(args.vcd, chans, args.rate)
        print(f"\nVCD written to {args.vcd}")
    if args.sr:
        write_sr(args.sr, chans, args.rate)
        print(f"sigrok session written to {args.sr}  (pulseview {args.sr})")


if __name__ == "__main__":
    main()
