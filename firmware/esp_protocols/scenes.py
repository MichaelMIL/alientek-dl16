# scenes.py — which protocol runs on which D1 mini pin, scene by scene.
#
# The nine free pins D0-D8 drive the protocols; the TX pin keeps sending "hello world" at
# 115200 8N1. A scene runs for a few seconds, repeating its bursts back to back, then the next
# scene starts. build.py turns this table into the files the ESP plays.
import proto as P

D0, D1, D2, D3, D4, D5, D6, D7, D8 = 16, 5, 4, 0, 2, 14, 12, 13, 15
PINS = (D0, D1, D2, D3, D4, D5, D6, D7, D8)
TX = 1
# GPIO → analyzer channel (1-based) on the bench rig (docs/hardware.md); only the PC test uses it
CHANNEL = {D4: 1, D3: 2, D2: 3, D1: 4, TX: 6, D8: 7, D7: 8, D6: 10, D0: 14, D5: 15}

# (name, idle levels {pin: level}, bursts); a burst is (label, function, args) — the function is
# called as function(wave, *args). "ws2812" bursts are sent with machine.bitstream on the ESP.
# The scene number (0-4) is what scene.txt on the board selects.
SCENES = [
    ("buses", {D1: 1, D2: 1, D5: 0, D6: 0, D7: 0, D8: 1, D3: 1, D4: 0, D0: 1}, [
        ("I2C D1/D2", P.i2c, (D1, D2, 0x50, 0x10, (0x48, 0x69, 0x21))),
        ("SPI D5-D8", P.spi, (D5, D7, D6, D8, (0x9F, 0, 0, 0), (0x00, 0xEF, 0x40, 0x18))),
        ("1-Wire D3", P.onewire, (D3,)),
        ("WS2812 D4", "ws2812", (D4, bytes((0x10, 0x00, 0x00, 0x00, 0x20, 0x00, 0x00, 0x00, 0x30)))),
        ("UART 9600 8E1 D0", P.uart, (D0, b"D1 mini\r\n", 9600, 8, "E")),
    ]),
    ("single pins", {D0: 1, D1: 1, D2: 1, D3: 1, D4: 1, D5: 0, D6: 1, D7: 1, D8: 0}, [
        ("IR NEC D0", P.ir_nec, (D0, 0x04, 0x08, False)),
        ("CAN 125k D1", P.can, (D1, 0x123, (0xDE, 0xAD, 0xBE, 0xEF), 125000)),
        ("DHT11 D2", P.dht11, (D2, 55, 24)),
        ("LIN D3", P.lin, (D3, 0x10, (0x01, 0x02, 0x03, 0x04))),
        ("DMX512 D4", P.dmx512, (D4, (255, 128, 64, 32, 16, 8, 4, 2))),
        ("USB PD D5", P.usb_pd, (D5, 0, 1)),
        ("MIDI D6", P.midi, (D6, 60, 100)),
        ("IR RC5 D7", P.ir_rc5, (D7, 0x05, 0x35)),
        ("UART 57600 inverted D8", P.uart, (D8, b"inverted\r\n", 57600, 8, "N", 1, True)),
    ]),
    ("debug", {D1: 0, D2: 1, D5: 0, D6: 0, D7: 0, D8: 0, D3: 0, D4: 1, D0: 1}, [
        ("SWD D1/D2", P.swd, (D1, D2)),
        ("JTAG D5-D8", P.jtag, (D5, D8, D7, D6)),
        ("MDIO D3/D4", P.mdio, (D3, D4)),
        ("UART 115200 D0", P.uart, (D0, b"ok\r\n", 115200)),
    ]),
    ("audio + input", {D1: 1, D2: 1, D3: 1, D4: 1, D5: 0, D6: 0, D7: 0, D8: 1, D0: 1}, [
        ("I2S D5-D7", P.i2s, (D5, D6, D7)),
        ("PS/2 D1/D2", P.ps2, (D1, D2)),
        ("Wiegand D3/D4", P.wiegand, (D3, D4)),
        ("IR SIRC D8", P.ir_sirc, (D8, 0x01, 0x15)),
        ("CAN 500k D0", P.can, (D0, 0x7E8, (0x02, 0x41, 0x0C), 500000)),
    ]),
    ("quad + tdm", {D5: 0, D8: 0, D7: 0, D6: 0, D1: 0, D2: 0, D3: 0, D4: 0, D0: 1}, [
        ("QSPI D5-D8,D1,D0", P.qspi, (D5, D0, (D7, D6, D1, D8), (0x9C, 0x3E, 0xA5, 0x5A, 0xF0, 0x87, 0x1B, 0xD2))),
        ("TDM D3/D4/D2", P.tdm, (D3, D4, D2, 24, 250)),
    ]),
]
