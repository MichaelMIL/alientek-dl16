# Vendor sample captures

Example sessions shipped with ATK-Logic (`/opt/apps/atk-logic/test/`), copied unchanged; only
`USB PD.atkdl` was renamed to `USB_PD.atkdl`. © 2024 ALIENTEK, Apache License 2.0
([LICENSE-ALIENTEK.txt](LICENSE-ALIENTEK.txt)), the license shipped with ATK-Logic.

They are real signals recorded with the vendor's analyzer and are used by
[`tests/test_vendor_samples.py`](../../tests/test_vendor_samples.py). Open them with
`atk.atkdl.read_atkdl()`, or in the web app (**Recordings → Open .atkdl**). Format:
[docs/protocol.md §9](../../docs/protocol.md#9-atkdl-session-files).

| File | Rate | Length | Channels | Signal | Our decoder result |
|------|------|--------|----------|--------|--------------------|
| `uart_tx_115200.atkdl` | 10 MHz | 100 ms | 0 | UART 115200 8N1 | "ALIENTEK" × 7 |
| `modbus.atkdl` | 100 MHz | 3.08 s | 0 TX, 1 RX | Modbus RTU over UART 9600 | 38 frames, all CRCs correct |
| `eeprom_24c02_i2c.atkdl` | 100 MHz | 1 s | 7 SCL, 6 SDA | I²C, 24C02 EEPROM at 0x50 | "STM32 IIC TEST" written and read back |
| `spi_flash_w25q128.atkdl` | 500 MHz | 1 ms | 0 CLK, 1 MISO, 2 MOSI, 3 CS | SPI flash read (`03 …`) | MISO "WarShipSTM…" — **SPI mode 3**; the decoder settings stored in the file say mode 2, which decodes garbage |
| `can_500K.atkdl` | 100 MHz | 5 ms | 0 | CAN 500 kbit/s | ID 0x012, 8 bytes 98–9F, CRC ok, no ACK (no other node) |
| `rgb_led_ws2812.atkdl` | 40 MHz | 1 s | 0 | WS2812 GRB | 21 frames × 10 LEDs: `#400000` × 110, `#202020` × 80, `#004000` × 20 |
| `pwm_10M_30_25.atkdl` | 200 MHz | 1 ms | 0 | PWM 10 MHz | no decoder (use measurements) |
| `AM230x_DHT11.atkdl` | 100 MHz | 1 s | 0 | DHT11 sensor | not supported |
| `USB_PD.atkdl` | 10 MHz | 5 s | 0 | USB Power Delivery CC | not supported |
| `swd.atkdl` | 100 MHz | 5 s | 0 SWDIO, 1 SWCLK | ARM SWD | not supported |
| `MIPI_DSI_lP.atkdl` | 100 MHz | 5 s | 0, 1 | MIPI DSI low-power | not supported |
