"""Single-pin protocol auto-detection (atk/autodetect.py) on synthetic signals (tests/synth.py)
and the vendor captures in data/vendor_samples. Run: python3 tests/test_autodetect.py"""
import os, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import numpy as np
import synth as S
from atk import analysis as A, atkdl as K, autodetect as D

VENDOR = os.path.join(ROOT, "data", "vendor_samples")
TEXT = b"Hello, world! The quick brown fox jumps 0123456789\r\n" * 3
RNG = np.random.default_rng(7)
FAILS = []


def top(sig, rate, ch=0):
    c = D.detect_channel(sig, rate, ch)
    return c[0] if c else None


def check(name, sig, rate, proto, conf=0.7, **params):
    """Best candidate is `proto` with confidence ≥ conf and the given params."""
    c = top(sig, rate)
    got = f"{c['protocol']} {c['confidence']} {c['label']!r}" if c else "nothing"
    ok = c is not None and c["protocol"] == proto and c["confidence"] >= conf and \
        all(c["params"].get(k) == v for k, v in params.items())
    print(f"{'ok ' if ok else 'FAIL'} {name:34s} → {got}" + ("" if ok else f"  (want {proto} {params}; {c and c['params']})"))
    if not ok:
        FAILS.append(name)
    return c


def own_decode_clean(c, sig, rate, name):
    """The produced decoder config (own types) decodes the signal without errors."""
    ann = A.run_decoders([sig], rate, [c["decoder"]])
    bad = [a for a in ann if a["kind"] == "err" and a.get("err") != "ack"]
    if not [a for a in ann if a["kind"] == "data"] or bad:
        print(f"FAIL {name}: decoder {c['decoder']} → {len(ann)} annotations, {len(bad)} errors")
        FAILS.append(name + " decode")
    return ann


def test_uart():
    cases = [
        ("UART 115200 8N1", S.uart(TEXT, 115200, 20e6), 20e6, dict(baud=115200, data_bits=8, parity="none", stop_bits=1, invert=False)),
        ("UART 9600 8N1 random gaps", S.uart(TEXT, 9600, 1e6, gap_bits=(0, 4)), 1e6, dict(baud=9600, data_bits=8)),
        ("UART 9600 7E1", S.uart(TEXT, 9600, 1e6, 7, "even", gap_bits=(0, 3)), 1e6, dict(baud=9600, data_bits=7, parity="even")),
        ("UART 57600 8O1 inverted", S.uart(bytes(range(60)), 57600, 10e6, 8, "odd", invert=True, lead=2e-3), 10e6,
         dict(baud=57600, parity="odd", invert=True)),
        ("UART 19200 9N1", S.uart(RNG.integers(0, 512, 80), 19200, 2e6, 9), 2e6, dict(baud=19200, data_bits=9, parity="none")),
        ("UART 115200 8N2 back to back", S.uart(RNG.integers(0, 256, 80), 115200, 20e6, stop_bits=2), 20e6,
         dict(baud=115200, data_bits=8, stop_bits=2)),
        ("UART 1 Mbaud 8E1", S.uart(RNG.integers(0, 256, 100), 1e6, 20e6, 8, "even"), 20e6, dict(baud=1000000, parity="even")),
        ("UART 3 Mbaud 8N1 @ 20 MS/s", S.uart(TEXT, 3e6, 20e6, gap_bits=1), 20e6, dict(baud=3000000)),
        ("UART odd baud 123456", S.uart(TEXT, 123456, 20e6), 20e6, dict(data_bits=8)),
        ("SBUS 100000 8E2 inverted", S.uart(RNG.integers(0, 256, 75), 100000, 10e6, 8, "even", 2, invert=True), 10e6,
         dict(baud=100000, parity="even", stop_bits=2, invert=True)),
        ("UART 300 baud", S.uart(b"slow line\r\n", 300, 100e3), 100e3, dict(baud=300)),
    ]
    for name, sig, rate, p in cases:
        c = check(name, sig, rate, "uart", 0.9, **p)
        if c and c["protocol"] == "uart":
            own_decode_clean(c, sig, rate, name)
    c = top(S.uart(TEXT, 123456, 20e6), 20e6)
    assert c and abs(c["params"]["baud"] / 123456 - 1) < 0.005, c and c["params"]
    assert c["preview"].startswith("Hello, world!"), c["preview"]
    assert c["decoder"]["fmt"] == "ascii" and c["decoder"]["ch"] == {"rx": 0}


def test_uart_family():
    lin = S.lin([(0x10, b"\x01\x02\x03\x04"), (0x22, None), (0x3C, bytes(range(8))), (0x10, b"\x05\x06\x07\x08")])
    check("LIN 19200 v2", lin, 2e6, "lin", 0.9, baud=19200, version=2)
    lin1 = S.lin([(0x05, b"\x11\x22"), (0x06, b"\x33\x44\x55\x66"), (0x07, b"\x77")], 9600, 1e6, version=1)
    check("LIN 9600 v1 (classic checksum)", lin1, 1e6, "lin", 0.9, baud=9600, version=1)
    dmx = S.dmx512([[0] + list(range(1, 60))] * 3)
    check("DMX512", dmx, 4e6, "dmx512", 0.9)
    dmx2 = S.dmx512([[0] + list(RNG.integers(0, 256, 100))] * 2, 8e6, break_us=176, mab_us=16)
    check("DMX512 176 µs break @ 8 MS/s", dmx2, 8e6, "dmx512", 0.9)
    midi = S.midi([[0x90, 60, 100], [0x80, 60, 0], [0x90, 64, 90], [0xB0, 7, 100], [0xC0, 5]])
    check("MIDI", midi, 1e6, "midi", 0.9, baud=31250)


def test_can():
    fr = [(0x123, b"\x01\x02\x03"), (0x7FF, b""), (0x12, bytes(range(8))), (0x456, b"\xff\xff\xff\xff\x00\x00")]
    for br, rate in ((1e6, 20e6), (500e3, 20e6), (250e3, 10e6), (125e3, 2e6), (50e3, 1e6), (83333, 2e6)):
        sig = S.can(fr * 2, br, rate)
        c = check(f"CAN {br / 1e3:g} kbit/s", sig, rate, "can", 0.9, bitrate=int(round(br)) if br != 83333 else 83333)
        if c and c["protocol"] == "can":
            own_decode_clean(c, sig, rate, f"CAN {br}")
    ext = S.can([(0x1ABCDE0, b"\xde\xad\xbe\xef"), (0x18FF50E5, b"\x01"), (0x100, b"\x02\x03")] * 2, 500e3, 20e6)
    check("CAN 500k extended IDs", ext, 20e6, "can", 0.9, bitrate=500000, extended=True)


def test_onewire():
    tr = [[0x33, 0x28, 0xAA, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66], [0xCC, 0x44], [0xCC, 0xBE, 0x50, 0x05]]
    sig = S.onewire(tr)
    c = check("1-Wire", sig, 2e6, "onewire", 0.9, overdrive=False)
    if c and c["protocol"] == "onewire":
        own_decode_clean(c, sig, 2e6, "1-Wire")
    check("1-Wire @ 20 MS/s", S.onewire(tr, 20e6), 20e6, "onewire", 0.9)
    check("1-Wire overdrive", S.onewire(tr, 8e6, True), 8e6, "onewire", 0.8, overdrive=True)


def test_ws2812():
    leds = [[0xFF0000, 0x00FF00, 0x0000FF, 0x123456, 0x000000, 0xFFFFFF]] * 3
    sig = S.ws2812(leds)
    c = check("WS2812 GRB @ 20 MS/s", sig, 20e6, "ws2812", 0.9, order="GRB")
    if c and c["protocol"] == "ws2812":
        ann = own_decode_clean(c, sig, 20e6, "WS2812")
        assert [a["val"] for a in ann if a["kind"] == "data"][:6] == leds[0]
    check("WS2812 @ 10 MS/s, short reset", S.ws2812(leds, 10e6, reset_us=55), 10e6, "ws2812", 0.9)
    check("WS2812 slow timing (0.3/0.9 µs)", S.ws2812(leds, 20e6, t0h=0.3, t1h=0.9, period=1.4), 20e6, "ws2812", 0.9)
    check("SK6812 RGBW", S.ws2812([[0x11223344, 0xFF000000, 0x00FF00FF, 0x80808080]] * 3, 20e6, "GRBW"), 20e6, "ws2812", 0.9, order="GRBW")
    check("WS2812 all LEDs off", S.ws2812([[0] * 8] * 3), 20e6, "ws2812", 0.7)


def test_ir():
    check("IR NEC", S.ir_nec([(0x00, 0x45), (0x10, 0x46)], repeats=2), 1e6, "ir_nec", 0.9, polarity="active-low")
    check("IR NEC active-high, ext. address", S.ir_nec([(0x1234, 0x45)], repeats=2, active_high=True), 1e6,
          "ir_nec", 0.8, polarity="active-high")
    check("IR NEC single frame", S.ir_nec([(0x04, 0x08)], repeats=0), 1e6, "ir_nec", 0.6)
    check("IR RC5", S.ir_rc5([(5, 53, 0), (5, 53, 0), (5, 12, 1)]), 1e6, "ir_rc5", 0.8, extended=False)
    check("IR RC5 extended active-high", S.ir_rc5([(0, 100, 0), (0, 100, 0), (0, 70, 1)], 2e6, True), 2e6,
          "ir_rc5", 0.8, extended=True, polarity="active-high")
    check("IR SIRC 12 bit", S.ir_sirc([(21, 1), (18, 1)]), 1e6, "ir_sirc", 0.9)
    check("IR SIRC 15 bit", S.ir_sirc([(21, 0x55)], nbits=15), 1e6, "ir_sirc", 0.8)
    check("IR SIRC 20 bit active-high", S.ir_sirc([(5, 0x1234)], nbits=20, active_high=True), 1e6, "ir_sirc", 0.8,
          polarity="active-high")


def test_am230x():
    check("AM2302", S.am230x([(45.5, 23.4), (45.6, -2.3), (46.0, 23.5)]), 1e6, "am230x", 0.8, device="am230x/rht")
    check("DHT11", S.am230x([(55, 30.9), (56, 31.0)], 2e6, dht11=True), 2e6, "am230x", 0.7, device="dht11")


def test_usb_pd():
    msgs = [(0x1161, [0x2701912C, 0x0002D0C8]), (0x0041, []), (0x1042, [0x1304B12C]), (0x0241, [])]
    check("USB PD", S.usb_pd(msgs), 10e6, "usb_pd", 0.85)
    check("USB PD @ 4 MS/s, 290 kbit/s", S.usb_pd(msgs * 2, 4e6, 290e3), 4e6, "usb_pd", 0.9)


def test_manchester_pwm_clock():
    bits = list(RNG.integers(0, 2, 64))
    check("Manchester 100 kbit/s", S.manchester(bits, 100e3, 10e6, frames=4, gap=1e-3), 10e6, "manchester", 0.5)
    check("PWM 1 kHz 25 %", S.pwm(1000, 0.25, 0.05), 20e6, "pwm", 0.9)
    c = check("PWM 20 kHz 80 %", S.pwm(20e3, 0.8, 0.01, 1e6), 1e6, "pwm", 0.9)
    assert c and abs(c["params"]["duty"] - 0.8) < 0.03 and abs(c["params"]["frequency_hz"] - 20e3) < 100
    check("Clock 1 MHz", S.pwm(1e6, 0.5, 0.002), 20e6, "clock", 0.9)
    check("Clock 10 MHz @ 100 MS/s", S.pwm(10e6, 0.5, 0.001, 100e6), 100e6, "clock", 0.9)
    c = check("Servo 50 Hz", S.servo([1.5] * 10 + [1.2] * 10), 1e6, "pwm", 0.8, servo=True)
    c = check("Clock in bursts", S.burst_clock(1e6, 8, 20, 50e-6), 20e6, "clock", 0.5)


def test_negatives():
    """Noise, idle lines, lone edges and plain clocks are not protocols."""
    proto = lambda c: c and c["protocol"] not in ("pwm", "clock") and c["confidence"] >= 0.5
    bad = []
    for seed in range(6):
        for mean, rate in ((5e-6, 20e6), (1e-3, 1e6), (100e-9, 100e6), (50e-6, 2e6)):
            c = top(S.noise(3000, mean, rate, seed), rate)
            if proto(c):
                bad.append((seed, mean, c["label"], c["confidence"]))
    for name, sig in (("idle high", S.constant(1, 10**6)), ("idle low", S.constant(0, 10**6)),
                      ("one edge", S.from_pulses([(1, 1e-3), (0, 1e-3)], 1e6)),
                      ("one pulse", S.from_pulses([(0, 1e-3), (1, 5e-6), (0, 1e-3)], 1e6)),
                      ("three pulses", S.from_pulses([(1, 1e-3), (0, 1e-4), (1, 1e-3), (0, 2e-4), (1, 1e-3), (0, 1e-5), (1, 1e-3)], 1e6))):
        c = top(sig, 1e6)
        if c:
            bad.append((name, c["label"], c["confidence"]))
    for name, sig, rate in (("clock 1 MHz", S.pwm(1e6, 0.5, 0.002), 20e6), ("clock 31250 Hz", S.pwm(15625, 0.5, 0.02, 1e6), 1e6),
                            ("PWM 400 kHz 33 %", S.pwm(400e3, 1 / 3, 0.002), 20e6),
                            ("clock 1.25 µs", S.pwm(800e3, 0.5, 0.002), 20e6)):
        c = D.detect_channel(sig, rate, 0)
        if any(proto(x) for x in c):
            bad.append((name, [(x["label"], x["confidence"]) for x in c]))
    print(("ok " if not bad else "FAIL") + f" negatives (noise × 24, idle, lone edges, clocks){'' if not bad else ': ' + str(bad)}")
    if bad:
        FAILS.append("negatives")
    r = D.detect([S.constant(1, 1000), S.from_pulses([(1, 1e-4), (0, 1e-4)], 1e6), S.noise(3000, 5e-6, 20e6)], 20e6, buses=False)
    assert r["idle"] == [0, 1] and r["best"] == [] and set(r["channels"]) == {0, 1, 2}, r


def test_window():
    """start / end select the part of the capture that is analysed."""
    rate = 2e6
    a = S.uart(TEXT, 115200, rate, lead=0)
    b = S.can([(0x100 + i, bytes([i])) for i in range(12)], 250e3, rate)
    sig = S.concat(a, b)
    ca = D.detect_channel(sig, rate, 0, 0, a.n)[0]
    cb = D.detect_channel(sig, rate, 0, a.n, None)[0]
    ok = ca["protocol"] == "uart" and cb["protocol"] == "can"
    print(f"{'ok ' if ok else 'FAIL'} window: [0, {a.n}) → {ca['label']}, [{a.n}, end) → {cb['label']}")
    if not ok:
        FAILS.append("window")


def test_detect_multi():
    """detect(): several channels, idle ones listed, two UARTs with equal settings → one decoder
    with rx + tx (from autodetect_bus if it provides a UART pair, else merged here)."""
    rate, n = 10e6, 10**6
    sigs = [S.pad(S.uart(TEXT, 115200, rate), n), S.pad(S.uart(TEXT[::-1], 115200, rate, seed=3), n),
            S.pad(S.can([(0x100 + i, bytes([i] * 4)) for i in range(10)], 500e3, rate), n),
            S.constant(1, n), S.pad(S.pwm(1000, 0.3, 0.1, rate), n)]
    r = D.detect(sigs, rate)
    best = {c["protocol"]: c for c in r["best"]}
    ok = (r["idle"] == [3] and "uart" in best and sorted(best["uart"]["channels"].values()) == [0, 1]
          and best.get("can", {}).get("channels") == {"rx": 2} and best.get("pwm", {}).get("channels") == {"data": 4})
    print(f"{'ok ' if ok else 'FAIL'} detect() 5 channels: " + "; ".join(f"{c['label']} {c['channels']}" for c in r["best"])
          + f"; idle {r['idle']}; {r['ms']} ms")
    if not ok:
        FAILS.append("detect multi")
    dec = best.get("uart", {}).get("decoder") or {}
    ann = A.run_decoders(sigs, rate, [dec]) if dec else []
    assert ann and not [a for a in ann if a["kind"] == "err"]
    r = D.detect(sigs, rate, [2], min_confidence=0.95)
    assert list(r["channels"]) == [2] and r["buses"] == []


def test_sigrok_configs():
    """Every "sigrok" decoder config produced is accepted by the sigrok route and decodes."""
    from atk import sigrok
    if not sigrok.available():
        print("skip sigrok configs (no libsigrokdecode decoders installed)")
        return
    b = S.Builder(4e6, 1, 20e-6)               # DMX with 1 bit inter-frame time (sigrok's dmx512 needs it)
    for p in [[0] + list(range(1, 30))] * 2:
        b.add(0, 120e-6).add(1, 12e-6)
        S.uart(p, 250000, 4e6, stop_bits=2, gap_bits=1, builder=b)
        b.add(1, 20e-6)
    cases = [("lin", S.lin([(0x10, b"\x01\x02"), (0x11, b"\x03")]), 2e6, "ID: 10"),
             ("dmx512", b.signal(20e-6), 4e6, "1 / 0x1"),
             ("midi", S.midi([[0x90, 60, 100], [0x80, 60, 0]]), 1e6, "note on"),
             ("ir_nec", S.ir_nec([(0x00, 0x45)], repeats=1), 1e6, "Command: 0x45"),
             ("ir_rc5", S.ir_rc5([(5, 53, 0), (5, 53, 0)]), 1e6, "Command: 53"),
             ("ir_sirc", S.ir_sirc([(21, 1)]), 1e6, ""),
             ("am230x", S.am230x([(45.5, 23.4), (45.6, 23.5)]), 1e6, "Humidity: 45.5"),
             ("usb_pd", S.usb_pd([(0x1161, [0x2701912C]), (0x0041, [])]), 10e6, "SOURCE CAP"),
             ("pwm", S.pwm(1000, 0.25, 0.01), 20e6, "25.0")]
    for proto, sig, rate, want in cases:
        c = next((x for x in D.detect_channel(sig, rate, 0) if x["protocol"] == proto), None)
        if c is None:
            print(f"FAIL sigrok {proto}: not detected")
            FAILS.append(f"sigrok {proto}")
            continue
        have = {d["id"] for d in sigrok.list_decoders()}
        missing = [i for i in c["decoder"]["ids"] if i not in have]
        if missing:                    # e.g. ir_sirc exists only in ATK-Logic's decoder folder
            print(f"skip sigrok {proto}: decoder {', '.join(missing)} not installed here")
            continue
        ann = A.run_decoders([sig], rate, [c["decoder"]])
        txt = " | ".join(a["text"] for a in ann)
        if "cannot import" in txt:
            print(f"note sigrok {proto}: decoder does not load here ({txt[:110]}…)")
            continue
        ok = want in txt and not any(a["text"].startswith("error:") for a in ann)
        print(f"{'ok ' if ok else 'FAIL'} sigrok {proto:8s} {c['decoder']['ids']} → {len(ann)} annotations")
        if not ok:
            print("     ", txt[:300])
            FAILS.append(f"sigrok {proto}")


def _vendor(name):
    return K.read_atkdl(os.path.join(VENDOR, name))


def test_vendor_samples():
    want = [("uart_tx_115200.atkdl", "uart", dict(baud=115200, data_bits=8, parity="none")),
            ("can_500K.atkdl", "can", dict(bitrate=500000)),
            ("rgb_led_ws2812.atkdl", "ws2812", {}),
            ("pwm_10M_30_25.atkdl", "pwm", {}),
            ("AM230x_DHT11.atkdl", "am230x", dict(device="dht11")),
            ("USB_PD.atkdl", "usb_pd", {})]
    for name, proto, params in want:
        d = _vendor(name)
        r = D.detect(d.signals, d.rate, d.enabled, buses=False)
        c = r["best"][0] if r["best"] else None
        ok = c is not None and c["protocol"] == proto and all(c["params"].get(k) == v for k, v in params.items())
        print(f"{'ok ' if ok else 'FAIL'} vendor {name:22s} → " + "; ".join(
            f"{x['label']} {x['confidence']} {x['channels']}" for x in r["best"]) + f"  ({r['ms']} ms)")
        if not ok:
            FAILS.append("vendor " + name)
    c = D.detect(*(lambda d: (d.signals, d.rate, d.enabled))(_vendor("pwm_10M_30_25.atkdl")), buses=False)["best"][0]
    assert abs(c["params"]["frequency_hz"] - 10e6) < 1e4 and abs(c["params"]["duty"] - 0.3) < 0.02, c["params"]
    # modbus: two UART lines at the baud rate in the file's decoder settings
    d = _vendor("modbus.atkdl")
    baud = d.our_decoders(sigrok=False)[0]["baud"]
    r = D.detect(d.signals, d.rate, d.enabled)
    u = [c for c in r["best"] if c["protocol"] == "uart"]
    chans = sorted(v for c in u for v in c["channels"].values())
    ok = chans == [0, 1] and all(c["params"]["baud"] == baud for c in u)
    print(f"{'ok ' if ok else 'FAIL'} vendor modbus.atkdl              → " + "; ".join(
        f"{c['label']} {c['confidence']} {c['channels']}" for c in r["best"]) + f"  (file: {baud} baud; {r['ms']} ms)")
    if not ok:
        FAILS.append("vendor modbus")
    # captures with bus protocols: no confident single-pin protocol claims on their lines
    for name in ("eeprom_24c02_i2c.atkdl", "spi_flash_w25q128.atkdl", "swd.atkdl"):
        d = _vendor(name)
        r = D.detect(d.signals, d.rate, d.enabled, buses=False)
        wrong = [c for ch in d.enabled for c in r["channels"][ch] if c["protocol"] not in ("clock", "pwm") and c["confidence"] >= 0.7]
        print(f"{'ok ' if not wrong else 'FAIL'} vendor {name:22s} single-pin: " + (
            "; ".join(f"{_ch(ch)} {r['channels'][ch][0]['label']} {r['channels'][ch][0]['confidence']}"
                      for ch in d.enabled if r["channels"][ch]) or "nothing") + f"  ({r['ms']} ms)")
        if wrong:
            FAILS.append("vendor " + name)


def _ch(c):
    return f"CH{c + 1:02d}"


def test_timing():
    """16 channels of a default capture (20 MS/s × 500 ms) with a few busy channels."""
    rate, n = 20e6, 10_000_000
    t = time.perf_counter()
    text = (TEXT * 40)[:5000]
    sigs = [S.pad(S.uart(text, 115200, rate), n),
            S.pad(S.can([(0x100 + i % 50, bytes([i % 256] * (i % 9))) for i in range(1500)], 500e3, rate), n),
            S.pwm(1000, 0.25, 0.5, rate), S.pwm(1e6, 0.5, 0.5, rate),
            S.pad(S.ws2812([[0x102030] * 30] * 600, rate, reset_us=300), n),
            S.pad(S.noise(150_000, 3e-6, rate, 1), n),
            S.pad(S.uart(RNG.integers(0, 256, 40000), 1e6, rate, 8, "even", gap_bits=(0, 3)), n),
            S.pad(S.onewire([[0xCC, 0x44], [0xCC, 0xBE, 1, 2, 3, 4, 5, 6, 7, 8, 9]] * 100, rate), n)]
    sigs += [S.constant(1, n) for _ in range(16 - len(sigs))]
    build = time.perf_counter() - t
    t = time.perf_counter()
    r = D.detect(sigs, rate, buses=False)
    dt = time.perf_counter() - t
    t = time.perf_counter()
    rb = D.detect(sigs, rate, buses=True)
    dtb = time.perf_counter() - t
    print("     " + "; ".join(f"{_ch(min(c['channels'].values()))} {c['label']}" for c in r["best"]))
    print(f"timing: 16 ch × 20 MS/s × 500 ms ({sum(s.nedges for s in sigs):,} edges): detect {dt * 1e3:.0f} ms "
          f"(buses=False), {dtb * 1e3:.0f} ms with buses; signals built in {build:.1f} s")
    want = {0: "uart", 1: "can", 2: "pwm", 3: "clock", 4: "ws2812", 6: "uart", 7: "onewire"}
    got = {min(c["channels"].values()): c["protocol"] for c in r["best"]}
    if any(got.get(k) != v for k, v in want.items()) or 5 in got or dt > 2.0:
        print(f"FAIL timing case: {got}")
        FAILS.append("timing")


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
    if FAILS:
        print(f"\n{len(FAILS)} FAILED: {FAILS}")
        sys.exit(1)
    print("\nall autodetect tests passed")
