"""sigrok decoders through atk.sigrok on the vendor captures. Skipped when libsigrokdecode's
decoders are not installed. Run: python3 tests/test_sigrok.py"""
import os, sys, warnings

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
warnings.simplefilter("ignore", SyntaxWarning)        # old escape sequences in some pd.py files
from atk import analysis as A, atkdl as K, sigrok as G

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "vendor_samples")


def load(name):
    return K.read_atkdl(os.path.join(DIR, name))


def texts(ann, row_part):
    return [a["text"] for a in ann if row_part in a["row"]]


def test_uart_and_can_match_ours():
    d = load("uart_tx_115200.atkdl")
    ann = G.decode(d.signals, d.rate, "uart", {"rx": 0}, {"baudrate": 115200})
    assert "".join(t for t in texts(ann, "RX") if len(t) == 2) == "414C49454E54454B" * 7
    d = load("can_500K.atkdl")
    ann = G.decode(d.signals, d.rate, "can", {"can_rx": 0}, {"nominal_bitrate": 500000})
    f = texts(ann, "Fields")
    assert "Identifier: 18 (0x12)" in f and "Data length code: 8" in f and "Data byte 7: 0x9f" in f


def test_stacks():
    d = load("modbus.atkdl")
    ann = A.run_decoders(d.signals, d.rate, d.our_decoders())        # file → uart + modbus
    crc = [a["text"] for a in ann if "->" in a["row"] and a["text"].startswith("CRC")]
    assert len(crc) == 38 and set(crc) == {"CRC correct"}
    d = load("eeprom_24c02_i2c.atkdl")
    ann = G.decode(d.signals, d.rate, ["i2c", "eeprom24xx"], {"scl": 7, "sda": 6})
    ops = texts(ann, "Operations")
    assert ops[0] == "Byte write (addr=00, 1 byte): 53" and len(ops) == 30


def test_protocols_we_lack():
    d = load("AM230x_DHT11.atkdl")
    ann = G.decode(d.signals, d.rate, "am230x", {"sda": 0}, {"device": "dht11"})
    assert "Humidity: 55.0 %" in texts(ann, "Results") and "Checksum: OK" in texts(ann, "Results")
    d = load("USB_PD.atkdl")
    ann = G.decode(d.signals, d.rate, "usb_power_delivery", {"cc1": 0})
    assert "[2] [Fixed] 9V 3A (27W)" in texts(ann, "Payload")
    d = load("swd.atkdl")
    ann = G.decode(d.signals, d.rate, "swd", {"swclk": 1, "swdio": 0}, start=40_000_000, end=42_000_000)
    assert "0x1ba01477" in texts(ann, "DATA") and "IDCODE" in texts(ann, "READ")


def test_vendor_only_decoder():
    """MIPI DSI exists only in ATK-Logic's decoder folder (skipped without it)."""
    if not any(x["id"] == "MIPI_DSI" for x in G.list_decoders()):
        print("    (no MIPI_DSI decoder — ATK-Logic not installed)")
        return
    d = load("MIPI_DSI_lP.atkdl")
    ann = G.decode(d.signals, d.rate, "MIPI_DSI", {"D0N": 0, "D0P": 1}, start=84_215_600, end=104_215_600)
    t = texts(ann, "LPData")
    assert t[0] == "Escape mode entry" and t[1:4] == ["0x87", "0x39", "0x04"]


if __name__ == "__main__":
    if not G.available():
        print("skipped: no sigrok decoders installed")
        sys.exit(0)
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok ", k)
    print("all sigrok tests passed")
