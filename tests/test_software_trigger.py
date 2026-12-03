"""
test_software_trigger.py — keeping captures by decoded data ("decoded match", any decoder).

atk.analysis.find_decoded on our decoders and a protocol-library decoder, the settings check,
and the web app worker keeping / dropping captures. No analyzer needed (signals rendered from the
D1 mini firmware's scenes). Run: python3 tests/test_software_trigger.py
"""
import json, os, sys, types, warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests"), os.path.join(ROOT, "firmware", "esp_protocols")]
warnings.simplefilter("ignore", SyntaxWarning)

from atk import analysis as A, sigrok as G          # noqa: E402
import scenes as SC                                  # noqa: E402
import test_esp_protocols as T                       # noqa: E402

RATE = 20e6
SIGS = T.render(SC.SCENES[0])                         # I²C, SPI, 1-Wire, WS2812, UART 9600 8E1
I2C = {"type": "i2c", "name": "I2C", "ch": {"scl": T.ch(SC.D1), "sda": T.ch(SC.D2)}}
UART = {"type": "uart", "name": "U", "ch": {"rx": T.ch(SC.D0)}, "baud": 9600, "parity": "even"}
SPI_LIB = {"type": "sigrok", "name": "L", "ids": ["spi"],
           "ch": {"clk": T.ch(SC.D5), "mosi": T.ch(SC.D7), "miso": T.ch(SC.D6), "cs": T.ch(SC.D8)}, "options": {}}


def hits(dec, match):
    return A.find_decoded(A.run_decoders(SIGS, RATE, [dec]), match)


def test_find_decoded():
    assert hits(I2C, "0x50 10") and hits(I2C, "0x48 69 21")         # address, register / read data
    assert not hits(I2C, "0x10 48") and not hits(I2C, "0x51")       # 50 10 50 48 …: order; 7-bit address
    assert hits(UART, "D1 mini") and hits(UART, "d1 MINI")          # text across characters
    assert not hits(UART, "hello")
    assert hits(UART, "0x44 31")                                    # "D1" as bytes
    if G.available():
        assert hits(SPI_LIB, "0xEF 40 18") and not hits(SPI_LIB, "0xEF 18")
    assert A.find_decoded([], "x") == [] and not hits(I2C, "  ")


def test_validate():
    from webapp import server as W
    cur = W.Worker(types.SimpleNamespace(store=W.Store())).settings
    kw = W.Worker._validate({"keep": "decoded", "keep_decoded": {"decoder": I2C, "match": "0x50"}}, cur)
    assert kw["keep_decoded"] == {"decoder": I2C, "match": "0x50"}
    for bad in ({"decoder": "i2c", "match": "x"}, {"decoder": {"ch": {}}, "match": "x"}):
        try:
            W.Worker._validate({"keep_decoded": bad}, cur)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass


def test_worker_keeps_by_decoded_match():
    from webapp import server as W

    class Srv:
        def __init__(self):
            self.store, self.logs, self.msgs = W.Store(), [], []

        def log(self, text, level="info"):
            self.logs.append((level, text))

        def publish(self, msg):
            self.msgs.append(json.loads(json.dumps(msg)))

    for match, kept in (("0x50 10", True), ("0x77", False), ("hello", False)):
        srv = Srv()
        w = W.Worker(srv)
        w.settings.update(keep="decoded", keep_decoded={"decoder": I2C, "match": match})
        c = types.SimpleNamespace(t_start=0.0, rate=RATE, channels=list(range(16)), truncated=False,
                                  depth=SIGS[0].n)
        w._process(c, SIGS, False, 0.0, None, w.settings)
        assert (len(srv.store.all()) == 1) == kept, (match, srv.logs)
        assert w.stats["skipped"] == (0 if kept else 1)


def main():
    bad = 0
    for name, f in list(globals().items()):
        if name.startswith("test_") and callable(f):
            try:
                f()
                print("ok ", name)
            except AssertionError as e:
                bad += 1
                print("FAIL", name, e)
    print("all software trigger tests passed" if not bad else f"{bad} failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
