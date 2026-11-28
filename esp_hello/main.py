# main.py — MicroPython on Wemos D1 mini (ESP8266)
# Sends "hello world\r\n" on UART0 TX (D1 mini "TX" pin = GPIO1) at 115200 8N1 every 500 ms.
# Probe the TX pin (and GND) with the logic analyzer.
# Ctrl-C over USB serial (e.g. `mpremote`) stops the loop.
import machine, time

uart = machine.UART(0, 115200)
led = machine.Pin(2, machine.Pin.OUT)  # onboard LED (active low) blinks per message

while True:
    led.value(0)
    uart.write(b"hello world\r\n")
    led.value(1)
    time.sleep_ms(500)
