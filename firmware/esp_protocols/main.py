# main.py — protocol test signals on every free pin of a Wemos D1 mini (ESP8266, MicroPython).
#
# TX (GPIO1) sends "hello world\r\n" at 115200 8N1 every 500 ms, as before. D0-D8 play the
# scenes built by build.py (scene0.bin …, see scenes.py), SCENE_S seconds each: buses (I²C, SPI,
# 1-Wire, WS2812, UART), single pins (IR NEC/RC5, CAN, DHT11, LIN, DMX512, USB PD, MIDI, inverted
# UART), debug (SWD, JTAG, MDIO, UART), audio + input (I²S, PS/2, Wiegand, IR SIRC, CAN 500k),
# quad + tdm (quad SPI, TDM).
#
# To stay on some scenes, put their numbers in scene.txt on the board, e.g.
#     mpremote connect /dev/ttyUSB0 exec "open('scene.txt','w').write('1')"
# and delete it to rotate through all again. Ctrl-C over USB serial stops the loop.
import gc, machine, os, time

try:                                     # radio off: fewer interrupts, steadier timing
    import network
    network.WLAN(network.STA_IF).active(False)
    network.WLAN(network.AP_IF).active(False)
except Exception:
    pass

machine.freq(160000000)
uart = machine.UART(0, 115200)
store = bytearray(8192)                  # one scene at a time (build.py checks the size)

import player

SCENE_S = 3
HELLO_MS = 500
PINS = (16, 5, 4, 0, 2, 14, 12, 13, 15)  # D0-D8

for p in PINS:
    machine.Pin(p, machine.Pin.OUT, value=0)
cal = player.calibrate(store)
gc.collect()
last = time.ticks_ms()


def order():
    files = sorted(f for f in os.listdir() if f.startswith("scene") and f.endswith(".bin"))
    try:
        with open("scene.txt") as f:
            sel = ["scene%d.bin" % int(x) for x in f.read().replace(",", " ").split()]
        sel = [f for f in sel if f in files]
        if sel:
            return sel
    except (OSError, ValueError):
        pass
    return files


def between():
    global last
    if time.ticks_diff(time.ticks_ms(), last) >= HELLO_MS:
        last = time.ticks_ms()
        uart.write(b"hello world\r\n")
    time.sleep_ms(1)


while True:
    for fn in order():
        recs = player.load(fn, store)
        end = time.ticks_add(time.ticks_ms(), SCENE_S * 1000)
        while time.ticks_diff(end, time.ticks_ms()) > 0:
            player.run(recs, store, between)
        recs = None
        gc.collect()
