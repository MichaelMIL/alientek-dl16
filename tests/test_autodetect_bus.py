"""Bus auto-detection (atk.autodetect_bus) on synthetic buses (tests/synth_bus.py) and the
vendor sample captures. Run: python3 tests/test_autodetect_bus.py"""
import os, sys, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from atk import analysis as A, atkdl as K
from atk.autodetect_bus import detect_buses
import synth_bus as S

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "vendor_samples")
ALL = list(range(16))
TIMES = {}


def run(name, sigs, rate, channels=ALL, **kw):
    t = time.perf_counter()
    r = detect_buses(sigs, rate, channels, **kw)
    TIMES[name] = (time.perf_counter() - t) * 1e3
    for c in r:                                   # contract: plain JSON-able dicts
        assert set(c) >= {"protocol", "label", "confidence", "channels", "params", "decoder", "evidence"}
        assert 0 <= c["confidence"] <= 1 and len(c.get("preview", "")) <= 60
    assert [c["confidence"] for c in r] == sorted((c["confidence"] for c in r), reverse=True)
    return r


def top(r, protocol, min_conf=0.7):
    hits = [c for c in r if c["protocol"] == protocol]
    assert hits, f"no {protocol} in {[(c['protocol'], c['confidence']) for c in r]}"
    c = hits[0]
    assert c["confidence"] >= min_conf, (protocol, c["confidence"], c["evidence"])
    assert r[0] is c, f"{protocol} not ranked first: {r[0]['label']} {r[0]['confidence']}"
    return c


def roles(c, truth, rename=None):
    want = {(rename or {}).get(k, k): v for k, v in truth.items()}
    assert c["channels"] == want, (c["protocol"], c["channels"], want)


def no_bus(r, what, min_conf=0.5):
    bad = [(c["label"], c["confidence"], c["channels"]) for c in r if c["confidence"] >= min_conf]
    assert not bad, f"{what}: false bus {bad}"


def decodes(sigs, rate, c, rows=1):
    """The produced decoder runs through run_decoders and gives data rows (own decoders only)."""
    ann = A.run_decoders(sigs, rate, [c["decoder"]])
    assert not [a for a in ann if a["kind"] == "err" and a["text"].startswith("error")], ann[:2]
    assert len([a for a in ann if a["kind"] == "data"]) >= rows
    return ann


# ---------------------------------------------------------------------------
# I²C
# ---------------------------------------------------------------------------

def test_i2c():
    for freq, nack, rl, seed in ((100e3, False, {"scl": 0, "sda": 1}, 1), (400e3, True, {"scl": 9, "sda": 4}, 2),
                                 (1e6, False, {"scl": 14, "sda": 2}, 3)):
        sigs, rate, tr = S.i2c(rate=20e6, freq=freq, nack=nack, roles=rl, seed=seed)
        c = top(run(f"i2c {freq / 1e3:.0f}k", sigs, rate), "i2c", 0.9)
        roles(c, tr["roles"])
        assert abs(c["params"]["freq_hz"] - freq) < 0.05 * freq, c["params"]
        assert 0x50 in c["params"]["addresses"] and (c["params"]["nacks"] > 0) == nack
        assert c["preview"].startswith("W 50")
        decodes(sigs, rate, c, 10)


def test_i2c_with_busy_channels():
    n, rate = 1_000_000, 20e6
    rl = S.shuffled_roles(["scl", "sda"], 21)
    extra = S.busy_extras(n, rate, [c for c in range(16) if c not in rl.values()][:6])
    sigs, rate, tr = S.i2c(rate=rate, n=n, roles=rl, extra=extra)
    c = top(run("i2c + 6 busy", sigs, rate), "i2c", 0.9)
    roles(c, tr["roles"])


# ---------------------------------------------------------------------------
# SPI / QSPI
# ---------------------------------------------------------------------------

def test_spi_modes():
    for mode in range(4):
        for bits in (8, 16):
            rl = S.shuffled_roles(["clk", "mosi", "miso", "cs"], mode * 10 + bits)
            sigs, rate, tr = S.spi(mode=mode, bits=bits, roles=rl, cs_active_low=mode != 2)
            c = top(run(f"spi mode {mode} {bits}", sigs, rate), "spi", 0.9)
            roles(c, tr["roles"])
            p = c["params"]
            assert (p["cpol"], p["cpha"], p["mode"], p["bits"]) == (mode >> 1, mode & 1, mode, bits), p
            assert p["cs_active_low"] == (mode != 2)
            ann = decodes(sigs, rate, c, 10)
            mosi = [a["val"] for a in ann if a["row"] == "SPI MOSI"]
            assert mosi[0] == 0x03, mosi[:4]           # every transaction starts with 0x03
    # coarse sampling: 3 and 4 samples per clock period (data changes in the launch-edge sample)
    for freq in (5e6, 6.67e6):
        for mode in range(4):
            sigs, rate, tr = S.spi(rate=20e6, freq=freq, mode=mode, n=400_000)
            c = top(run(f"spi {freq / 1e6:.3g} MHz @ 20 MS/s mode {mode}", sigs, rate), "spi", 0.85)
            roles(c, tr["roles"])
            assert c["params"]["mode"] == mode


def test_spi_without_cs_or_miso():
    sigs, rate, tr = S.spi(mode=1, bits=16, cs=False, roles={"clk": 5, "mosi": 3, "miso": 12})
    c = top(run("spi no CS", sigs, rate), "spi", 0.7)
    roles(c, tr["roles"])
    assert c["params"]["bits"] == 16 and c["params"]["mode"] == 1
    sigs, rate, tr = S.spi(mode=0, miso=False, roles={"clk": 7, "mosi": 0, "cs": 15})
    c = top(run("spi no MISO", sigs, rate), "spi", 0.85)
    roles(c, tr["roles"])
    sigs, rate, tr = S.spi(mode=3, miso=False, cs=False, roles={"clk": 2, "mosi": 11})
    c = top(run("spi clk+mosi", sigs, rate), "spi", 0.7)
    roles(c, tr["roles"])
    assert c["params"]["mode"] == 3


def test_spi_with_busy_channels():
    n, rate = 1_000_000, 20e6
    rl = S.shuffled_roles(["clk", "mosi", "miso", "cs"], 33)
    extra = S.busy_extras(n, rate, [c for c in range(16) if c not in rl.values()][:8])
    sigs, rate, tr = S.spi(rate=rate, n=n, freq=2e6, mode=3, roles=rl, extra=extra)
    c = top(run("spi + 8 busy", sigs, rate), "spi", 0.9)
    roles(c, tr["roles"])


def test_qspi():
    sigs, rate, tr = S.qspi(roles={"clk": 3, "cs": 0, "io0": 5, "io1": 6, "io2": 8, "io3": 9})
    c = top(run("qspi", sigs, rate), "qspi", 0.7)
    roles(c, tr["roles"])
    assert c["decoder"]["ids"] == ["qspi"] and c["params"]["lines"] == 4


# ---------------------------------------------------------------------------
# I²S / TDM
# ---------------------------------------------------------------------------

def test_i2s():
    for fs, bits, rl in ((48000, 32, {"bclk": 0, "ws": 1, "sd": 2}), (44100, 16, {"bclk": 10, "ws": 3, "sd": 7})):
        sigs, rate, tr = S.i2s(rate=20e6, fs=fs, bits=bits, roles=rl)
        c = top(run(f"i2s {bits}", sigs, rate), "i2s", 0.85)
        roles(c, tr["roles"], {"bclk": "sck"})
        assert c["params"]["bits"] == bits and abs(c["params"]["fs_hz"] - fs) < 0.01 * fs, c["params"]


def test_tdm():
    sigs, rate, tr = S.i2s(rate=50e6, fs=48000, bits=32, tdm_slots=8, roles={"bclk": 4, "ws": 2, "sd": 13})
    c = top(run("tdm 8x32", sigs, rate), "tdm", 0.8)
    roles(c, tr["roles"], {"bclk": "clock", "ws": "frame", "sd": "data"})
    p = c["params"]
    assert p["frame_bits"] == 256 and (p["slots"], p["bits"]) == (8, 32), p
    assert c["decoder"]["options"] == {"bps": 32, "channels": 8, "edge": "rising"}


# ---------------------------------------------------------------------------
# SWD / JTAG / MDIO / PS/2 / Wiegand
# ---------------------------------------------------------------------------

def test_swd():
    for reset, rl in ((True, {"swclk": 0, "swdio": 1}), (False, {"swclk": 12, "swdio": 6})):
        sigs, rate, tr = S.swd(roles=rl, reset=reset, freq=2e6)
        c = top(run(f"swd reset={reset}", sigs, rate), "swd", 0.85)
        roles(c, tr["roles"])
        assert c["decoder"]["ids"] == ["swd"]


def test_jtag():
    rl = S.shuffled_roles(["tck", "tms", "tdi", "tdo"], 41)
    sigs, rate, tr = S.jtag(roles=rl)
    c = top(run("jtag", sigs, rate), "jtag", 0.8)
    roles(c, tr["roles"])
    assert c["decoder"]["ch"] == tr["roles"]


def test_mdio():
    sigs, rate, tr = S.mdio(roles={"mdc": 8, "mdio": 2})
    c = top(run("mdio", sigs, rate), "mdio", 0.9)
    roles(c, tr["roles"])
    assert c["params"]["phy_addresses"] == [1]


def test_ps2():
    sigs, rate, tr = S.ps2(roles={"clk": 1, "data": 0})
    c = top(run("ps2", sigs, rate), "ps2", 0.9)
    roles(c, tr["roles"])
    assert c["preview"].startswith("1C F0 1C 32")


def test_wiegand():
    sigs, rate, tr = S.wiegand(roles={"d0": 3, "d1": 5})
    c = top(run("wiegand", sigs, rate), "wiegand", 0.9)
    roles(c, tr["roles"])
    assert c["params"]["bits"] == 26


# ---------------------------------------------------------------------------
# UART pair
# ---------------------------------------------------------------------------

def test_uart_pair():
    for baud, parity in ((115200, "none"), (9600, "even")):
        sigs, rate, tr = S.uart_pair(baud=baud, parity=parity, roles={"tx": 2, "rx": 9})
        c = top(run(f"uart pair {baud}", sigs, rate), "uart", 0.85)
        assert set(c["channels"].values()) == {2, 9}
        assert c["params"]["baud"] == baud and c["params"]["parity"] == parity, c["params"]
        ann = decodes(sigs, rate, c, 10)
        assert not [a for a in ann if a["kind"] == "err"]


# ---------------------------------------------------------------------------
# Several buses at once
# ---------------------------------------------------------------------------

def merge(n, rate, *caps):
    out = [A.Signal(0, np.zeros(0, np.int64), n) for _ in range(16)]
    for sigs, r, tr in caps:
        assert r == rate
        for c in tr["roles"].values():
            out[c] = sigs[c]
    return out


def test_three_buses():
    n, rate = 2_000_000, 20e6
    i2c = S.i2c(rate=rate, n=n, roles={"scl": 11, "sda": 4})
    spi = S.spi(rate=rate, n=n, mode=2, roles={"clk": 0, "mosi": 7, "miso": 14, "cs": 2})
    ser = S.uart_pair(rate=rate, n=n, baud=57600, roles={"tx": 5, "rx": 13})
    sigs = merge(n, rate, i2c, spi, ser)
    sigs[9] = S.pwm(n, rate, 1e3, 0.25)
    r = run("i2c + spi + uart pair + pwm", sigs, rate)
    got = {c["protocol"]: c for c in r if c["confidence"] >= 0.7}
    assert got["i2c"]["channels"] == i2c[2]["roles"]
    assert got["spi"]["channels"] == spi[2]["roles"]
    assert set(got["uart"]["channels"].values()) == {5, 13}
    # channel subset: only the I²C pins
    r = run("subset", sigs, rate, channels=[4, 11])
    assert [c["protocol"] for c in r] == ["i2c"]


# ---------------------------------------------------------------------------
# Negatives
# ---------------------------------------------------------------------------

def test_negatives():
    n, rate = 1_000_000, 20e6
    idle = [A.Signal(0, np.zeros(0, np.int64), n) for _ in range(16)]
    sigs = list(idle)
    sigs[0], sigs[1] = S.pwm(n, rate, 1e3, 0.3), S.pwm(n, rate, 10e3, 0.5)
    no_bus(run("pwm pair", sigs, rate), "PWM pair")
    sigs = list(idle)                                      # phase-locked clocks: 1 MHz, /64, /128
    sigs[0], sigs[1], sigs[2] = S.pwm(n, rate, 1e6), S.pwm(n, rate, 1e6 / 64), S.pwm(n, rate, 1e6 / 128)
    no_bus(run("divided clocks", sigs, rate), "divided clocks")
    sigs = list(idle)
    sigs[3] = S.uart_line(n, rate, 115200, b"hello\r\n").signal(n)
    sigs[4] = S.uart_line(n, rate, 9600, b"other\r\n").signal(n)
    no_bus(run("two uarts", sigs, rate), "two UARTs at different bauds")
    sigs = [S.noise(n, 200 + 50 * c, seed=c, level0=c & 1) for c in range(16)]
    no_bus(run("noise x16", sigs, rate), "noise")
    sigs = list(idle)
    sigs[6] = S.pwm(n, rate, 2e6)
    no_bus(run("clock alone", sigs, rate), "clock")
    sigs = list(idle)
    sigs[0], sigs[1] = S.pwm(n, rate, 1e6), S.noise(n, 500, seed=9)
    no_bus(run("clock + noise", sigs, rate), "clock + noise")
    no_bus(run("busy extras", S.assemble({}, n, S.busy_extras(n, rate, range(16))), rate), "unrelated activity")
    assert run("idle", idle, rate) == [] and run("one channel", idle, rate, channels=[3]) == []


# ---------------------------------------------------------------------------
# Vendor captures
# ---------------------------------------------------------------------------

def load(name):
    return K.read_atkdl(os.path.join(DIR, name))


def stored_channels(d):
    """{decoder channel id: index} of the file's first decoder (as ATK-Logic saved it)."""
    x = d.decoders[0]
    main = x[x["main"]["first"]]
    return {c["id"]: int(c["value"]) for c in main["channels"] + main.get("opt_channels", [])
            if str(c.get("value", "-")).lstrip("-").isdigit()}


def test_vendor_i2c_eeprom():
    d = load("eeprom_24c02_i2c.atkdl")
    c = top(run("vendor eeprom_24c02_i2c", d.signals, d.rate), "i2c", 0.9)
    assert c["channels"] == stored_channels(d) == {"scl": 7, "sda": 6}
    assert c["params"]["addresses"] == [0x50]
    ann = decodes(d.signals, d.rate, c, 50)
    assert "STM32 IIC TEST" in "".join(chr(a["val"]) for a in ann if a["kind"] == "data" and 32 <= a["val"] < 127)


def test_vendor_spi_flash():
    d = load("spi_flash_w25q128.atkdl")
    c = top(run("vendor spi_flash_w25q128", d.signals, d.rate), "spi", 0.9)
    assert c["channels"] == stored_channels(d), (c["channels"], stored_channels(d))
    assert c["params"]["mode"] == 3 and c["params"]["bits"] == 8 and c["params"]["cs_active_low"]
    ann = decodes(d.signals, d.rate, c, 20)
    assert [a["val"] for a in ann if a["row"] == "SPI MOSI"][0] == 0x03
    assert b"WarShipSTM" in bytes(a["val"] for a in ann if a["row"] == "SPI MISO")


def test_vendor_swd():
    d = load("swd.atkdl")
    c = top(run("vendor swd", d.signals, d.rate), "swd", 0.9)
    assert c["channels"] == stored_channels(d) == {"swclk": 1, "swdio": 0}


def test_vendor_others():
    """modbus = RX/TX pair at 9600; the single-pin captures and MIPI DSI LP give no bus."""
    d = load("modbus.atkdl")
    c = top(run("vendor modbus", d.signals, d.rate), "uart", 0.85)
    assert c["params"]["baud"] == 9600 and set(c["channels"].values()) == {0, 1}
    for name in ("MIPI_DSI_lP", "uart_tx_115200", "can_500K", "USB_PD", "pwm_10M_30_25",
                 "rgb_led_ws2812", "AM230x_DHT11"):
        d = load(name + ".atkdl")
        no_bus(run(f"vendor {name}", d.signals, d.rate), name)


# ---------------------------------------------------------------------------
# Produced sigrok configs run (small windows), timing on a full-size capture
# ---------------------------------------------------------------------------

def test_sigrok_configs_run():
    from atk import sigrok as G
    if not G.available():
        print("   (sigrok decoders not installed: skipped)")
        return
    ids = {d["id"] for d in G.list_decoders()}
    cases = [S.i2s(n=200_000), S.i2s(rate=50e6, tdm_slots=8, n=400_000), S.swd(n=200_000), S.jtag(n=200_000),
             S.mdio(n=200_000), S.ps2(n=60_000), S.qspi(n=100_000)]
    for sigs, rate, tr in cases:
        r = detect_buses(sigs, rate, ALL)
        c = r[0]
        assert c["protocol"] == tr["protocol"], (c["protocol"], tr["protocol"])
        dec = c["decoder"]
        if not all(i in ids for i in dec["ids"]):     # qspi: only in ATK-Logic's decoder folder
            print(f"   ({', '.join(dec['ids'])} not installed here: run skipped)")
            continue
        ann = A.run_decoders(sigs, rate, [dec])
        assert ann and not [a for a in ann if a["text"].startswith("error")], (tr["protocol"], ann[:2])
    # wiegand's decoder steps sample by sample: only check the config is accepted on a short window
    sigs, rate, tr = S.wiegand(frames=2)
    c = detect_buses(sigs, rate, ALL)[0]
    ann = A.run_decoders(sigs, rate, [dict(c["decoder"], end=60_000)])
    assert not [a for a in ann if a["text"].startswith("error")], ann[:2]
    assert any("26 bits" in a["text"] for a in ann), ann[:4]


def test_timing_full_capture():
    """16 channels, 20 MS/s × 500 ms: SPI, I²C, UART pair, PWM, noise and a 1 MHz clock."""
    n, rate = 10_000_000, 20e6
    spi = S.spi(rate=rate, n=n, freq=4e6, mode=0, words=16, roles={"clk": 0, "mosi": 1, "miso": 2, "cs": 3})
    i2c = S.i2c(rate=rate, n=n, freq=400e3, roles={"scl": 4, "sda": 5})
    ser = S.uart_pair(rate=rate, n=n, baud=115200, roles={"tx": 6, "rx": 7})
    sigs = merge(n, rate, spi, i2c, ser)
    sigs[8] = S.pwm(n, rate, 1e6)                            # 1 M edges: cut at 200 k
    sigs[9] = S.pwm(n, rate, 1e3, 0.2)
    sigs[10] = S.noise(n, 30, seed=3)                        # ~330 k edges
    sigs[11] = S.noise(n, 3000, seed=4)
    t = time.perf_counter()
    r = run("full 16 ch × 10 M samples", sigs, rate)
    dt = time.perf_counter() - t
    got = {c["protocol"]: c["channels"] for c in r if c["confidence"] >= 0.7}
    assert got["spi"] == spi[2]["roles"] and got["i2c"] == i2c[2]["roles"], got
    assert set(got["uart"].values()) == {6, 7}
    assert dt < 2.0, f"{dt:.2f} s"


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok ", k)
    print("timing (ms):")
    for k, v in TIMES.items():
        print(f"   {v:8.1f}  {k}")
    print("all bus auto-detection tests passed")
