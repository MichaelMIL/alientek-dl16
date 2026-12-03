"""
test_protocol_library.py — the protocol library (atk.sigrok): ATK-Logic's protocol lists,
automatic lower layers, custom decoders, reload, failure handling.

Skipped when no decoders are installed; the ATK-Logic list check needs ATK-Logic's decoder
folder (/opt/apps/atk-logic/decoders). Run: python3 tests/test_protocol_library.py
"""
import os, shutil, sys, tempfile, warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
warnings.simplefilter("ignore", SyntaxWarning)
from atk import atkdl as K, sigrok as G           # noqa: E402

SAMPLES = os.path.join(ROOT, "data", "vendor_samples")

# ATK-Logic's "Base Protocol" and "Upper Layer Protocol" lists (product page), as decoder ids
ATK_BASE = """aud avr_pdi caliper can rgb_led_ws281x em4100 em4305 flexray graycode guess_bitrate ir_rc5
ir_rc6 ir_sirc jitter numbers_and_state miller morse xy2-100 jtag onewire_link spi ps2 emmc_sd sda2506
sae_j1850_vpw dcc st7735 dali swd stepper_motor rpm wiegand ieee488 z80 usb_signalling cjtag j1708
microwire gpib sent i2c rvswd pwm sony_md seven_segment lfast counter signature dcf77
usb_power_delivery parallel i2s tlc5620 ir_irmp OneSingleWire sdq lpc afsk mdio rinnai-control-panel
t55xx pjdl cec qi MIPI_DSI ir_recoil ook sle44xx delta-sigma ir_ltto timing spdif uart pcfx_cntrlr tmc
adb swim bean maple_bus qspi mvb mcs48 ir_nec sdcard_sd hdlc swi dsi iso7816 rc_encode
X10_RF""".split()
ATK_UPPER = """ac97 ad79x0 ad5626 ade77xx eeprom24xx arm_itm arm_tpiu atsha204a avr_isp eeprom93xx ds2408 edid
ltc26x7 ltc242x mxc6225xu lin lm75 nrf24l01 nrf905 nes_gamepad pjon ps2_keyboard rfm12 usb_packet
rgb_led_spi jtag_avr tca6408a streletz max6954 st25r39xx_spi tcs3472x tm1637 tm1638 tmp102 usb_request
adns5020 adxl345 am230x ds243x ltar_smartdevice cfp dmx512 ds28ea00 jtag_ejtag ltar_smartdevice_decode
hdcp i2cdemux i2cfilter modbus amulet_ascii xfp midi mlx90614 pan1321 jtag_stm32 x2444m sdcard_spi
ook_vis spiflash onewire_network slip ds18b20 sipi hdmi_scdc sbus_futaba bh1750 boost ds3231 st25dv
ook_oregon ssd1306 crsf cyrf6936 adf435x sony_md_decode cc1101 enc28j60 nunchuk mpu6050 ir_ltto_decode
arm_etmv3 max7219 rtc8564 as5047 bluetooth_h4 ds1307 mrf24j40 pca9571 ssi32 tdm_audio""".split()


def ids():
    return {d["id"]: d for d in G.list_decoders()}


def test_atk_logic_lists():
    if not os.path.isdir(G.VENDOR_DIR):
        print("    (ATK-Logic not installed: list check skipped)")
        return
    L = ids()
    have = set(L) | ({"X10_RF"} if "X10 RF Decoding" in L else set())   # (that id has spaces)
    missing = [i for i in ATK_BASE + ATK_UPPER if i not in have]
    assert not missing, missing
    upper_without_chain = [i for i in ATK_UPPER if L[i]["kind"] == "upper" and not L[i]["chain"]]
    assert not upper_without_chain, upper_without_chain
    print(f"    {len(ATK_BASE)} base + {len(ATK_UPPER)} upper-layer ATK-Logic protocols, "
          f"{len(L)} decoders in all")


def test_chains():
    L = ids()
    assert L["eeprom24xx"]["chain"] == ["i2c", "eeprom24xx"]
    assert L["modbus"]["chain"] == ["uart", "modbus"]
    assert G.complete_stack(["eeprom24xx"]) == ["i2c", "eeprom24xx"]
    assert G.complete_stack(["uart", "modbus"]) == ["uart", "modbus"]
    if os.path.isdir(G.VENDOR_DIR):
        assert L["udp"]["chain"] == ["nrzi", "4b5b", "ethernet", "ipv4", "udp"]
        assert L["ds18b20"]["chain"] == ["onewire_link", "onewire_network", "ds18b20"]
        assert L["ps2_keyboard"]["chain"] == ["ps2", "ps2_keyboard"]       # needs ATK-Logic's ps2
        assert L["tm1637"]["chain"] == ["tmc", "tm1637"]


def test_upper_layer_alone_decodes():
    d = K.read_atkdl(os.path.join(SAMPLES, "eeprom_24c02_i2c.atkdl"))
    ann = G.decode(d.signals, d.rate, ["eeprom24xx"], {"scl": 7, "sda": 6})
    ops = [a["text"] for a in ann if "Operations" in a["row"]]
    assert ops[0] == "Byte write (addr=00, 1 byte): 53" and len(ops) == 30


def test_custom_examples():
    L = ids()
    assert L["pulse_width"]["origin"] == "custom" and L["text_lines"]["chain"] == ["uart", "text_lines"]
    d = K.read_atkdl(os.path.join(SAMPLES, "uart_tx_115200.atkdl"))
    ann = G.decode(d.signals, d.rate, ["text_lines"], {"rx": 0}, {"baudrate": 115200})
    lines = [a["text"] for a in ann if a["row"].endswith("RX lines")]
    assert lines and set(lines) == {"ALIENTEK"}, lines[:3]
    ann = G.decode(d.signals, d.rate, "pulse_width", {"data": 0})
    assert any(a["text"] == "High 8.7 µs" for a in ann)                     # one bit at 115200


BROKEN = '''
import sigrokdecode as srd
class Decoder(srd.Decoder):
    api_version = 3
    id = "%s"
    name = longname = desc = "test"
    license = "mit"
    inputs = ["logic"]
    outputs = []
    tags = []
    channels = ({"id": "data", "name": "D", "desc": "d"},)
    annotations = (("edge", "Edge"),)
    def start(self):
        self.out = self.register(srd.OUTPUT_ANN)
    def decode(self):
        n = 0
        while True:
            self.wait({0: "e"})
            self.put(self.samplenum, self.samplenum + 1, self.out, [0, ["edge"]])
            n += 1
            if n == 5:
                raise RuntimeError("%s")
'''


def test_reload_and_failure():
    tmp = tempfile.mkdtemp(prefix="atk-dec-")
    try:
        os.makedirs(os.path.join(tmp, "zz_broken"))
        with open(os.path.join(tmp, "zz_broken", "__init__.py"), "w") as f:
            f.write("from .pd import Decoder\n")
        with open(os.path.join(tmp, "zz_broken", "pd.py"), "w") as f:
            f.write(BROKEN % ("zz_broken", "boom"))
        G.SEARCH_PATH.insert(0, tmp)
        assert "zz_broken" in {d["id"] for d in G.reload()}                # picked up by reload()
        d = K.read_atkdl(os.path.join(SAMPLES, "uart_tx_115200.atkdl"))
        ann = G.decode(d.signals, d.rate, "zz_broken", {"data": 0})
        # like libsigrokdecode: what was found stays, the failure becomes an error annotation
        assert [a["text"] for a in ann[:5]] == ["edge"] * 5
        assert ann[-1]["kind"] == "err" and "RuntimeError: boom" in ann[-1]["text"]
    finally:
        if tmp in G.SEARCH_PATH:
            G.SEARCH_PATH.remove(tmp)
        shutil.rmtree(tmp, ignore_errors=True)
        G.reload()
    assert "zz_broken" not in ids()


def main():
    if not G.available():
        print("no sigrok decoders installed — skipped")
        return 0
    bad = 0
    for name, f in list(globals().items()):
        if name.startswith("test_") and callable(f):
            try:
                f()
                print("ok ", name)
            except AssertionError as e:
                bad += 1
                print("FAIL", name, e)
    print("all protocol library tests passed" if not bad else f"{bad} failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
