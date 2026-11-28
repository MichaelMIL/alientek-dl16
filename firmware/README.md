# `firmware/` — test-signal firmware

`esp_hello/main.py` — MicroPython script for a Wemos D1 mini (ESP8266): sends
`hello world\r\n` at 115 200 baud on its TX pin every 500 ms. Used as the known signal for
reverse-engineering and testing. Wiring and flashing: [docs/hardware.md](../docs/hardware.md).

A flash backup of the board (`d1mini_backup.bin`) is kept here locally and gitignored — it
may contain Wi-Fi credentials.
