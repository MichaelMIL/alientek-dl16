"""xwd2png.py — convert a 24/32-bit TrueColor XWD window dump to PNG (no PIL needed).
    xwd -id <window> -silent | python3 docs/tools/xwd2png.py out.png"""
import struct, sys, zlib
import numpy as np

data = sys.stdin.buffer.read()
f = struct.unpack(">25I", data[:100])
hsize, w, h, byte_order, bpp, bpl, ncolors = f[0], f[4], f[5], f[7], f[11], f[12], f[19]
rmask, gmask, bmask = f[14], f[15], f[16]
off = hsize + ncolors * 12
if bpp != 32:
    sys.exit(f"unsupported bits_per_pixel {bpp}")
px = np.frombuffer(data[off:off + bpl * h], dtype="<u4" if byte_order == 0 else ">u4").reshape(h, bpl // 4)[:, :w]
def chan(mask):
    shift = (mask & -mask).bit_length() - 1
    return ((px & mask) >> shift).astype(np.uint8)
rgb = np.dstack([chan(rmask), chan(gmask), chan(bmask)])
raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))
def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + \
      chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
open(sys.argv[1], "wb").write(png)
print(f"wrote {sys.argv[1]} ({w}x{h})")
