"""
make_diagrams.py — regenerate the SVG diagrams in docs/images/.

    source myenv/bin/activate
    python3 docs/tools/make_diagrams.py

The UART waveform figure is drawn from real captured data (data/raw/capture_hello.bin,
falling back to the newest recording in data/recordings/).
"""
from __future__ import annotations

import glob, os, sys
from html import escape

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "docs", "images")
sys.path.insert(0, ROOT)

# palette (readable on GitHub light and dark — every SVG has its own background)
BG, CARD, LINE, TEXT, MUTED = "#ffffff", "#f5f7fb", "#d5dbe5", "#18212d", "#5d6b7e"
BLUE, GREEN, ORANGE, PURPLE, RED, TEAL, YELLOW = ("#3b7cff", "#1fb57a", "#f08a24", "#8b5cf6",
                                                   "#e5484d", "#0ea5b7", "#d4a106")
SANS = "Inter, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "'JetBrains Mono', 'Cascadia Code', Menlo, Consolas, monospace"


class SVG:
    def __init__(self, w, h, title=""):
        self.w, self.h, self.parts = w, h, []
        self.parts.append(f'<rect width="{w}" height="{h}" rx="14" fill="{BG}"/>')
        if title:
            self.text(24, 34, title, size=18, weight=700)

    def add(self, s):
        self.parts.append(s)

    def rect(self, x, y, w, h, fill=CARD, stroke=LINE, rx=10, sw=1.2, extra=""):
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" '
                 f'stroke="{stroke}" stroke-width="{sw}" {extra}/>')

    def text(self, x, y, s, size=13, color=TEXT, weight=400, anchor="start", mono=False, extra=""):
        self.add(f'<text x="{x}" y="{y}" font-family="{MONO if mono else SANS}" font-size="{size}" '
                 f'fill="{color}" font-weight="{weight}" text-anchor="{anchor}" {extra}>{escape(str(s))}</text>')

    def line(self, x1, y1, x2, y2, color=MUTED, sw=1.5, dash=None, arrow=False, extra=""):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        m = ' marker-end="url(#arrow)"' if arrow else ""
        self.add(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{sw}"{d}{m} {extra}/>')

    def path(self, d, color=MUTED, sw=1.5, fill="none", arrow=False, dash=None):
        m = ' marker-end="url(#arrow)"' if arrow else ""
        ds = f' stroke-dasharray="{dash}"' if dash else ""
        self.add(f'<path d="{d}" stroke="{color}" stroke-width="{sw}" fill="{fill}"{m}{ds}/>')

    def box(self, x, y, w, h, title, lines=(), accent=BLUE, title_size=14):
        self.rect(x, y, w, h)
        self.add(f'<rect x="{x}" y="{y + 10}" width="4" height="{h - 20}" rx="2" fill="{accent}"/>')
        self.text(x + 16, y + 24, title, size=title_size, weight=700)
        for i, l in enumerate(lines):
            mono = l.startswith("`")
            self.text(x + 16, y + 44 + i * 17, l.strip("`"), size=11.5, color=MUTED, mono=mono)

    def save(self, name):
        defs = (f'<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="11" '
                f'markerHeight="11" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{MUTED}"/>'
                f'</marker></defs>')
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
               f'viewBox="0 0 {self.w} {self.h}">{defs}' + "".join(self.parts) + "</svg>\n")
        with open(os.path.join(OUT, name), "w") as f:
            f.write(svg)
        print("wrote", name)


# ---------------------------------------------------------------------------
def architecture():
    s = SVG(1000, 560, "Software architecture")
    s.box(30, 60, 270, 120, "Browser — webapp/static/", ["index.html · style.css · app.js",
                                                "canvas waveform, decoders UI,", "live console, themes"], BLUE)
    s.box(30, 220, 270, 100, "atk.record (CLI)", ["headless continuous recorder", "live UART print → data/recordings/"], TEAL)
    s.box(365, 60, 290, 160, "webapp/server.py (aiohttp)", ["REST API + WebSocket events", "Worker thread owns the device",
                                                          "Store: captures as edge lists", "recording → data/recordings/*.npz"], GREEN)
    s.box(365, 260, 290, 110, "atk.analysis", ["edges · waveform summaries", "UART / SPI / I²C decoders",
                                                   "export .sr · .vcd · .csv"], PURPLE)
    s.box(710, 60, 260, 160, "atk.driver", ["class ATK — one libusb1 handle", "init() · boot() · capture()",
                                                "32 queued async 16 KB reads", "frame parser → Capture"], ORANGE)
    s.box(710, 260, 260, 110, "atk.protocol", ["command builders + gCRC32", "rate · depth · trigger · PWM",
                                           "identity / capability parsers"], YELLOW)
    s.box(710, 420, 260, 110, "ATK DL16 Plus", ["USB 2.0 · EP 0x02 OUT / 0x81 IN", "16 ch · 1 MS/s – 1 GS/s",
                                                 "no vendor software needed"], RED)
    s.box(365, 420, 290, 110, "ATK-Logic (vendor app)", ["not needed — only an optional", "fallback in init(allow_atk=True)",
                                                          ""], MUTED)
    s.box(30, 420, 270, 110, "mcp_server/", ["MCP server for AI assistants", "24 tools · stdio transport",
                                              "auto-starts the webapp backend"], RED)
    s.path("M300,470 C 335,470 335,190 362,190", arrow=True)
    s.text(322, 330, "HTTP", size=10, color=MUTED, anchor="middle")
    s.line(300, 120, 362, 120, arrow=True); s.text(331, 112, "HTTP/WS", size=10, color=MUTED, anchor="middle")
    s.line(655, 140, 707, 140, arrow=True)
    s.line(510, 220, 510, 257, arrow=True)
    s.path("M300,270 C 520,240 600,250 707,200", arrow=True)
    s.line(840, 220, 840, 257, arrow=True)
    s.path("M840,370 L840,417", arrow=True); s.text(848, 400, "libusb · USB 2.0", size=10.5, color=MUTED)
    s.path("M655,475 L707,475", arrow=True, dash="5 4"); s.text(681, 467, "optional", size=10, color=MUTED, anchor="middle")
    s.save("architecture.svg")


# ---------------------------------------------------------------------------
def command_layout():
    from atk import protocol
    cmd = protocol.CMD_SAMPLE_RATE
    s = SVG(1000, 470, "2048-byte command = four 512-byte records (example: type 0x11 sample rate / depth)")
    cols = [BLUE, GREEN, ORANGE, PURPLE]
    x0, y0, cw = 150, 70, 44
    s.text(x0 - 10, y0 + 2, "offset", size=11, color=MUTED, anchor="end")
    for i, lab in enumerate(["+0", "+1", "+2", "+3", "+4", "+5", "+6", "+7", "+8 … +511"]):
        s.text(x0 + i * cw + cw / 2 + (30 if i == 8 else 0), y0 + 2, lab, size=10.5, color=MUTED, anchor="middle", mono=True)
    for r in range(4):
        y = y0 + 14 + r * 46
        s.text(x0 - 10, y + 24, f"0x{r * 0x200:03X}", size=12, color=MUTED, anchor="end", mono=True)
        rec = cmd[r * 512:r * 512 + 8]
        for i in range(8):
            fill = "#eef1f6" if i < 2 else cols[r] + "22"
            stroke = LINE if i < 2 else cols[r]
            s.rect(x0 + i * cw + 2, y, cw - 4, 34, fill=fill, stroke=stroke, rx=6)
            s.text(x0 + i * cw + cw / 2, y + 22, f"{rec[i]:02x}", size=13, mono=True, anchor="middle",
                   color=MUTED if i < 2 else TEXT, weight=400 if i < 2 else 600)
        s.rect(x0 + 8 * cw + 2, y, 130, 34, fill="#fafbfc", stroke=LINE, rx=6)
        s.text(x0 + 8 * cw + 67, y + 22, "00 × 504", size=12, mono=True, anchor="middle", color=MUTED)
        s.text(x0 + 8 * cw + 150, y + 22, f"record {r}", size=12, color=cols[r], weight=600)
    s.text(x0, 285, "Read the 16-bit words round-robin: r0w0, r1w0, r2w0, r3w0, r0w1, r1w1, …  →  de-interleaved byte stream:",
           size=12.5, color=MUTED)
    stream = []
    for i in range(3):
        for r in range(4):
            o = r * 512 + 2 + 2 * i
            stream.append((cmd[o:o + 2], r))
    flat = [(b, r) for w, r in stream for b in w]
    L = flat[2][0]
    groups = [("0a", "magic"), ("type", None), ("len", None)]
    x, y = 40, 310
    bw = 37
    for k, (b, r) in enumerate(flat[:3 + L + 4]):
        kind = "hdr" if k < 3 else "pay" if k < 3 + L else "crc"
        fill = {"hdr": "#e8f0ff", "pay": "#e7f8f0", "crc": "#fdecec"}[kind]
        st = {"hdr": BLUE, "pay": GREEN, "crc": RED}[kind]
        s.rect(x + k * bw, y, bw - 4, 32, fill=fill, stroke=st, rx=6)
        s.text(x + k * bw + (bw - 4) / 2, y + 21, f"{b:02x}", size=13, mono=True, anchor="middle", weight=600)
        s.add(f'<rect x="{x + k * bw + 4}" y="{y + 36}" width="{bw - 12}" height="3" rx="1.5" fill="{cols[r]}"/>')
    def brace(a, b, label, color, dy=0):
        xa, xb = x + a * bw, x + b * bw - 4
        s.path(f"M{xa},{y + 50} L{xa},{y + 56} L{xb},{y + 56} L{xb},{y + 50}", color=color)
        s.text((xa + xb) / 2, y + 74 + dy, label, size=12, color=color, anchor="middle", weight=600)
    brace(0, 3, f"0a · type 0x11 · len {L}", BLUE, dy=20)
    brace(3, 3 + L, "flags · threshold 1.6 V · rate 20 MHz · depth 10 000 000 · trigger 100 000 · 0b", GREEN)
    brace(3 + L, 3 + L + 4, "gCRC32", RED, dy=20)
    s.text(40, 440, "Checksum = vendor gCRC32: zlib CRC-32 with the register starting at 0, inverted, over "
                    "[type, len, payload] (not 0a / 0b), stored little-endian.", size=12, color=MUTED)
    s.save("command_layout.svg")


# ---------------------------------------------------------------------------
def stream_frame():
    s = SVG(1000, 520, "Capture stream format")
    s.text(24, 64, "One 2048-byte frame (4 × 512-byte sectors, 16-bit words interleaved round-robin like commands)",
           size=13, color=MUTED)
    x, y, W = 40, 80, 920
    # header words
    items = [("type", "010a data · 060a idle", BLUE, 190, "bytes 0-1"),
             ("len", "07f2 = 2034", ORANGE, 140, "bytes 2-3"),
             ("channel", "0 … 15", PURPLE, 120, "bytes 4-5"),
             ("samples", "len − 2 bytes · 1 bit per sample · LSB first", GREEN, 360, "bytes 6 … 2037"),
             ("00 0b", "trailer", RED, 110, "bytes 2038-2039")]
    cx = x
    for name, desc, col, w, rng in items:
        s.rect(cx, y, w - 6, 46, fill=col + "1f", stroke=col, rx=8)
        s.text(cx + (w - 6) / 2, y + 20, name, size=13, weight=700, anchor="middle", mono=True)
        s.text(cx + (w - 6) / 2, y + 37, desc, size=10.5, color=MUTED, anchor="middle")
        s.text(cx + (w - 6) / 2, y + 64, rng, size=10.5, color=MUTED, anchor="middle", mono=True)
        cx += w

    # capture layout
    y2 = 200
    s.text(24, y2, "A default capture (16 channels, 10 M samples each = 500 ms at 20 MS/s) = 11 056 frames ≈ 22.6 MB",
           size=13, color=MUTED)
    y2 += 18
    seq = [("0a04", "header", BLUE, 70), ("0a03", "", TEAL, 52)]
    cx = x
    for lab, sub, col, w in seq:
        s.rect(cx, y2, w - 4, 40, fill=col + "22", stroke=col, rx=6)
        s.text(cx + (w - 4) / 2, y2 + 25, lab, size=11.5, mono=True, anchor="middle", weight=600)
        cx += w
    chcols = [RED, ORANGE, YELLOW, GREEN, TEAL, BLUE, PURPLE, "#d946ef"]
    for k in range(16):
        w = 26
        col = chcols[k % 8]
        s.rect(cx, y2, w - 3, 40, fill=col + "26", stroke=col, rx=5)
        s.text(cx + (w - 3) / 2, y2 + 25, str(k), size=10.5, mono=True, anchor="middle")
        cx += w
    s.text(cx + 8, y2 + 17, "× 615 groups", size=12, color=MUTED)
    s.text(cx + 8, y2 + 34, "+ 16 short frames", size=12, color=MUTED)
    cx2 = cx + 130
    s.rect(cx2, y2, 958 - cx2, 40, fill="#eef1f6", stroke=LINE, rx=6)
    s.text((cx2 + 958) / 2, y2 + 17, "0a06 idle", size=11, mono=True, anchor="middle", color=MUTED)
    s.text((cx2 + 958) / 2, y2 + 33, "until STOP", size=10.5, anchor="middle", color=MUTED)
    s.path(f"M{x + 122},{y2 + 52} L{x + 122},{y2 + 60} L{x + 122 + 16 * 26 - 3},{y2 + 60} L{x + 122 + 16 * 26 - 3},{y2 + 52}", color=MUTED)
    s.text(x + 122 + 8 * 26, y2 + 78, "one data frame per channel, round-robin (frame word 2 = channel)", size=11.5,
           color=MUTED, anchor="middle")

    # numbers table
    y3 = 340
    rows = [("data frames", "enabled channels × ⌈depth/8 ÷ 2032⌉ — default 16 × (615 + 1) = 9 856"),
            ("bytes / channel", "615 × 2032 + 336 = 1 250 016 → first 1 250 000 used (= 10 000 000 samples)"),
            ("last 16 bytes", "0x55 / 0xAA padding — discarded"),
            ("sample rate", "1 MS/s – 1 GS/s (rate index in 0x11); default 20 MS/s, first measured as 173.6 samples per UART bit"),
            ("transport", "16 KB bulk IN transfers; host must keep ~32 queued or the device aborts the capture")]
    for i, (k, v) in enumerate(rows):
        yy = y3 + i * 30
        s.rect(x, yy - 18, W, 26, fill=CARD if i % 2 == 0 else BG, stroke="none", rx=4)
        s.text(x + 12, yy, k, size=12.5, weight=600)
        s.text(x + 170, yy, v, size=12.5, color=MUTED)
    s.save("stream_frame.svg")


# ---------------------------------------------------------------------------
def capture_sequence():
    msgs = [
        ("h", "CMD_PROBE  0a 81 0b", "", None),
        ("d", "identity  0a 81 01 61 01 09 02 00  (rev a, fw 9.2)", "", None),
        ("h", "CMD_CFG_0  0a 87 00 0b  ·  CMD_CFG_1  0a 87 01 0b", "", None),
        ("d", "2 × ack  0a 87 01 NN  (NN = session counter)", "", None),
        ("h", "GetDeviceData  type 0x10", "", None),
        ("d", "capability  0a 02 10 02 36 …  (+ cycling 0d 00 16 0b blocks if already armed)", "", None),
        ("note", "if already armed: STOP + re-arm (START_A, CFG_1, PWM stops, 0x18, START)", "boot", None),
        ("h", "PWM1 stop · PWM0 stop (type 0x17)  ·  CMD_START 0a 87 00 0b", "", None),
        ("d", "ack → device idle", "", None),
        ("sep", "capture loop (≈ 0.65 s per iteration)", "", None),
        ("h", "CMD_CFG_1", "", None),
        ("d", "ack", "", None),
        ("h", "capture parameters  type 0x11  (rate · depth · threshold)", "", None),
        ("note", "host queues 32 × 16 KB async IN transfers", "", None),
        ("h", "simple trigger  type 0x12  (conditions · channels)", "", None),
        ("d", "stream: 0a04 · 0a03 · 9 856 data frames (~0.5 s, ~40 MB/s) · 0a06 idle", "", "big"),
        ("h", "CMD_STOP  type 0x15", "", None),
        ("d", "drain remaining 0a06 frames → idle, loop", "", None),
    ]
    H = 90 + len(msgs) * 34 + 20
    s = SVG(1000, H, "Boot and capture sequence")
    hx, dx = 150, 850
    top = 60
    s.rect(hx - 70, top, 140, 34, fill="#e8f0ff", stroke=BLUE); s.text(hx, top + 22, "Host (atk.driver)", size=13, weight=700, anchor="middle")
    s.rect(dx - 70, top, 140, 34, fill="#fdecec", stroke=RED); s.text(dx, top + 22, "DL16 Plus", size=13, weight=700, anchor="middle")
    s.line(hx, top + 34, hx, H - 20, color=LINE, sw=2, dash="4 4")
    s.line(dx, top + 34, dx, H - 20, color=LINE, sw=2, dash="4 4")
    y = top + 64
    for kind, label, tag, style in msgs:
        if kind == "h":
            s.line(hx + 4, y, dx - 6, y, color=BLUE, sw=1.6, arrow=True)
            s.text((hx + dx) / 2, y - 7, label, size=12, anchor="middle", mono=True)
        elif kind == "d":
            s.add(f'<line x1="{dx - 4}" y1="{y}" x2="{hx + 6}" y2="{y}" stroke="{GREEN if style else MUTED}" '
                  f'stroke-width="{4 if style else 1.4}" {"" if style else "stroke-dasharray=\"6 4\""} marker-end="url(#arrow)"/>')
            s.text((hx + dx) / 2, y - 8, label, size=12, anchor="middle", color=GREEN if style else MUTED,
                   weight=600 if style else 400)
        elif kind == "note":
            s.rect(hx + 60, y - 18, dx - hx - 120, 24, fill="#fff7e6", stroke=ORANGE, rx=6)
            s.text((hx + dx) / 2, y - 2, label, size=11.5, anchor="middle", color="#9a5b00")
        elif kind == "sep":
            s.line(40, y - 4, 960, y - 4, color=PURPLE, sw=1, dash="2 4")
            s.rect(380, y - 16, 240, 22, fill="#f3edff", stroke=PURPLE, rx=11)
            s.text(500, y - 1, label, size=11.5, anchor="middle", color=PURPLE, weight=600)
        y += 34
    s.save("capture_sequence.svg")


# ---------------------------------------------------------------------------
def wiring():
    s = SVG(1000, 460, "Test setup — Wemos D1 mini (ESP8266) → DL16 Plus, plus a PWM loop-back")
    # analyzer header
    ax, ay = 80, 90
    s.rect(ax - 30, ay - 30, 470, 200, fill="#1f242c", stroke="#11151a", rx=16)
    s.text(ax + 205, ay - 6, "DL16 Plus — 20-pin header (as printed on the case)", size=12, color="#cfd6df", anchor="middle")
    top = ["PWM0", "G", "7", "6", "5", "4", "3", "2", "1", "0"]
    bot = ["PWM1", "G", "15", "14", "13", "12", "11", "10", "9", "8"]
    pin = {}
    for i, (t, b) in enumerate(zip(top, bot)):
        x = ax + 12 + i * 42
        s.text(x, ay + 22, t, size=11, color="#e6ebf1", anchor="middle", mono=True)
        s.text(x, ay + 132, b, size=11, color="#e6ebf1", anchor="middle", mono=True)
        for yy, lab in ((ay + 50, t), (ay + 92, b)):
            s.rect(x - 9, yy - 9, 18, 18, fill="#3a414b", stroke="#59616c", rx=3)
            s.add(f'<rect x="{x - 3}" y="{yy - 3}" width="6" height="6" fill="#d6b45c"/>')
            pin[lab] = (x, yy)
    s.text(ax + 205, ay + 160, "software names: CH01 = pin 0 … CH16 = pin 15", size=11.5, color="#9aa6b5", anchor="middle")
    # D1 mini
    bx, by = 640, 70
    s.rect(bx, by, 300, 250, fill="#1d5fb8", stroke="#14478c", rx=14)
    s.rect(bx + 90, by + 20, 120, 80, fill="#c9d1db", stroke="#9aa5b2", rx=6)
    s.text(bx + 150, by + 66, "ESP-12F", size=13, anchor="middle", weight=700, color="#2a3340")
    s.text(bx + 170, by + 130, "WEMOS D1 mini", size=15, anchor="middle", weight=700, color="#ffffff")
    s.text(bx + 170, by + 150, "ESP8266 · CH340 USB-serial", size=11.5, anchor="middle", color="#d7e4ff")
    s.text(bx + 170, by + 168, "MicroPython", size=11.5, anchor="middle", color="#d7e4ff")
    s.text(bx + 170, by + 185, "firmware/esp_hello", size=11, anchor="middle", color="#d7e4ff", mono=True)
    labels = ["TX", "RX", "D1", "D2", "D3", "D4", "G", "5V"]
    d1 = {}
    for i, lab in enumerate(labels):
        y = by + 26 + i * 27
        s.rect(bx + 10, y - 8, 16, 16, fill="#e8c766", stroke="#a88a32", rx=8)
        s.text(bx + 34, y + 4, lab, size=11.5, color="#ffffff", mono=True)
        d1[lab] = (bx + 10, y)
    s.rect(bx + 120, by + 238, 60, 22, fill="#c0c7d0", stroke="#8e98a5", rx=4)
    s.text(bx + 150, by + 276, "USB → host (/dev/ttyUSB0)", size=11, anchor="middle", color=MUTED)

    def wire(a, b, col, label):
        (x1, y1), (x2, y2) = a, b
        mx = (x1 + x2) / 2
        s.path(f"M{x1},{y1} C{x1},{y1 - 70} {mx},{y2} {x2},{y2}", color=col, sw=3)
        return mx
    # PWM0 → pin 2 jumper, routed between the two header rows
    (px, py), (qx, qy) = pin["PWM0"], pin["2"]
    s.path(f"M{px},{py} L{px},{py + 21} L{qx},{py + 21} L{qx},{qy}", color=PURPLE, sw=3)
    wire(pin["1"], d1["TX"], ORANGE, "")
    wire(pin["0"], d1["RX"], RED, "")
    gx, gy = ax + 12 + 42, ay + 92          # bottom-row G pin, routed under the analyzer
    ry = ay + 190
    tx, ty = d1['G']
    s.path(f"M{gx},{gy} L{gx},{ry - 12} Q{gx},{ry} {gx + 12},{ry} L{tx - 40},{ry} "
           f"Q{tx - 20},{ry} {tx - 20},{ry - 20} L{tx - 20},{ty + 12} Q{tx - 20},{ty} {tx},{ty}", color="#222", sw=3)
    lx, ly = 60, 345
    for i, (col, t) in enumerate([(ORANGE, "D1 TX (GPIO1)  →  pin 1  =  CH02   —  'hello world\\r\\n' @115200 8N1 every 500 ms"),
                                  (RED, "D1 RX (GPIO3)  →  pin 0  =  CH01   —  idle high (USB-serial chip TX)"),
                                  ("#222", "GND  →  G"),
                                  (PURPLE, "jumper PWM0  →  pin 2  =  CH03   —  the analyzer's own PWM output as a test signal")]):
        s.add(f'<rect x="{lx}" y="{ly + i * 26 - 10}" width="26" height="5" rx="2" fill="{col}"/>')
        s.text(lx + 38, ly + i * 26 - 3, t, size=12.5, mono=True)
    s.save("wiring.svg")


# ---------------------------------------------------------------------------
def uart_waveform():
    import numpy as np
    from atk import driver as D
    from atk import analysis as A
    from atk.recordings import load_capture_file

    src = os.path.join(ROOT, "data", "raw", "capture_hello.bin")
    if os.path.exists(src):
        sig = A.signals_from_packed(D.split_channels(open(src, "rb").read()))[1]
        origin = "data/raw/capture_hello.bin"
    else:
        f = sorted(glob.glob(os.path.join(ROOT, "data", "recordings", "*", "cap_*.npz")))[-1]
        sig = load_capture_file(f)[1][1]
        origin = os.path.relpath(f, ROOT)
    ann = A.decode_uart(sig, D.SAMPLE_RATE, 115200)
    if not ann:
        print("no UART data found for waveform figure"); return
    rate = D.SAMPLE_RATE
    s0 = ann[0]["s"] - 400
    s1 = ann[-1]["e"] + 400
    W, X0, X1 = 1000, 40, 960
    s = SVG(W, 420, f"Real capture: 'hello world\\r\\n' on CH02 (115200 8N1, 20 MS/s) — from {origin}")
    sx = lambda t: X0 + (t - s0) / (s1 - s0) * (X1 - X0)

    def trace(y_hi, y_lo, a, b, scale):
        e = sig.e[(sig.e > a) & (sig.e < b)]
        lvl = int(sig.level_at([a])[0])
        d = f"M{scale(a):.1f},{y_hi if lvl else y_lo}"
        for t in e:
            d += f" L{scale(t):.1f},{y_hi if lvl else y_lo}"
            lvl ^= 1
            d += f" L{scale(t):.1f},{y_hi if lvl else y_lo}"
        d += f" L{scale(b):.1f},{y_hi if lvl else y_lo}"
        s.path(d, color=ORANGE, sw=1.8)

    # top: whole message
    s.text(X0, 62, f"whole message — {fmt_t((s1 - s0) / rate)} window", size=12, color=MUTED)
    trace(80, 118, s0, s1, sx)
    for a in ann:
        xa, xb = sx(a["s"]), sx(a["e"])
        s.rect(xa + 1, 128, xb - xa - 2, 22, fill=GREEN + "22", stroke=GREEN, rx=5)
        s.text((xa + xb) / 2, 143, a["text"] if a["text"] != " " else "␣", size=12, mono=True, anchor="middle", weight=600)

    # bottom: zoom on first byte with bit grid
    a = ann[0]
    spb = rate / 115200
    z0, z1 = a["s"] - spb * 1.2, a["s"] + spb * 10.6
    zx = lambda t: X0 + (t - z0) / (z1 - z0) * (X1 - X0)
    s.text(X0, 196, f"zoom on 'h' = 0x68 — one bit = {spb:.1f} samples = {fmt_t(spb / rate)}", size=12, color=MUTED)
    names = ["start"] + [f"b{i}" for i in range(8)] + ["stop"]
    for k in range(10):
        xa, xb = zx(a["s"] + k * spb), zx(a["s"] + (k + 1) * spb)
        s.rect(xa, 206, xb - xa, 120, fill=(BLUE if k in (0, 9) else PURPLE) + ("14" if k % 2 else "0a"), stroke="none", rx=0)
        s.text((xa + xb) / 2, 222, names[k], size=11, color=MUTED, anchor="middle")
        mid = a["s"] + (k + 0.5) * spb
        bit = int(sig.level_at([int(mid)])[0])
        s.add(f'<circle cx="{zx(mid):.1f}" cy="{250 if bit else 300}" r="4" fill="{BLUE}"/>')
        s.text((xa + xb) / 2, 345, str(bit), size=13, mono=True, anchor="middle", weight=700)
    trace(250, 300, z0, z1, zx)
    s.text(X0, 375, "data bits are sent LSB first: b0…b7 = 0 0 0 1 0 1 1 0  →  0b01101000 = 0x68 = 'h'.  "
                    "Blue dots = mid-bit sample points used by the decoder.", size=12, color=MUTED)
    s.text(X0, 398, "This 173.6-samples-per-bit measurement is how the 20 MS/s sample rate was determined.",
           size=12, color=MUTED)
    s.save("uart_hello.svg")


def fmt_t(t):
    return f"{t * 1e6:.1f} µs" if t < 1e-3 else f"{t * 1e3:.2f} ms"


# ---------------------------------------------------------------------------
def reader_comparison():
    s = SVG(1000, 300, "Why async reads: one blocking read vs. 32 queued transfers")
    for row, (title, col, n_ok, note) in enumerate([
            ("pyusb, 1 synchronous read at a time", RED, 3, "device aborts after ~48 KB (FIFO overflow in the read gaps)"),
            ("libusb1 async, 32 × 16 KB queued", GREEN, 40, "full capture: 9 856 frames, 0 errors, ~40 MB/s")]):
        y = 70 + row * 110
        s.text(40, y, title, size=13.5, weight=700)
        s.text(40, y + 18, note, size=12, color=MUTED)
        x = 40
        for i in range(40):
            if row == 0:
                ok = i < n_ok
                w = 18
                if i % 1 == 0 and i < n_ok:
                    s.rect(x, y + 32, w, 26, fill=col + "33", stroke=col, rx=4)
                    x += w + 14  # visible gap between reads
                elif i == n_ok:
                    s.text(x + 6, y + 50, "✕ stream stops", size=12.5, color=RED, weight=700)
                    break
            else:
                s.rect(x, y + 32, 20, 26, fill=col + "33", stroke=col, rx=4)
                x += 22
        if row == 1:
            s.text(x + 8, y + 50, "…", size=16, color=GREEN, weight=700)
    s.save("reader_comparison.svg")


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    architecture()
    command_layout()
    stream_frame()
    capture_sequence()
    wiring()
    uart_waveform()
    reader_comparison()
