# Functions in the vendor binary that we don't implement

**Done since this list was made (2026-11-29):** long stream captures, faster streaming on few
channels, glitch filter, waveform search, the version display (§5), loop with interval and
raw binary export.

From static analysis of `/opt/apps/atk-logic/ATK-Logic` (disassembly, embedded QML) and the manual,
2026-11-29. **Nothing here was sent to the device** unless marked *verified*. "Likely" marks a
reading of the code that has not been tested.

## 1. Device commands

Short commands (`0a <cls> … 0b`, MCU):

| Command | Vendor function | What it does | Our status |
|---------|-----------------|--------------|------------|
| `0a 80 "ATK-LOGIC-ANALYZER"` | `EnterBootloader` | restart the MCU into its bootloader | not implemented — **dangerous** |
| `0a 81 0b` | `GetMCUVersion` | identity / version | used |
| `0a 82 "ATK-LOGIC-ANALYZER-MCU-V1"` | `EnterHardwareUpdate(true)` | start MCU firmware update | not implemented — **dangerous** |
| `0a 83 <len u16> <data> 0b` | `SendUpdateData` (MCU) | MCU firmware block | not implemented — **dangerous** |
| `0a 84 0b` | `RestartMCU` | reboot the MCU (the app uses it around a firmware update) | not implemented — useful for recovery without replugging, risk unknown |
| `0a 85 "ATK-LOGIC-ANALYZER-FPGA-V1"` | `EnterHardwareUpdate(false)` | start FPGA firmware update | not implemented — **dangerous** |
| `0a 86 <len u16> <data> 0b` | `SendUpdateData` (FPGA) | FPGA firmware block | not implemented — **dangerous** |
| `0a 87 00 0b` | `fpgaDormancy` | put the FPGA to sleep | sent as `CMD_CFG_0` / `CMD_START`, no API |
| `0a 87 01 0b` | `fpgaActive` | wake the FPGA (so PWM needs it first) | sent as `CMD_CFG_1`, no API |
| `0a 88 0b` | `GetResetState` | likely reads the sleep/awake state. **Dead code: nothing calls it** | not implemented |

Long commands (2048 B, FPGA) — the complete set is `0x10`–`0x15`, `0x17`, `0x18`; no `0x16`, nothing above `0x18`:

| Command | Vendor function | What it does | Our status |
|---------|-----------------|--------------|------------|
| `0x12` trailer byte 1 | collect type *Instant* | capture at once, ignoring trigger conditions | always 0 |
| `0x12` trailer byte 2 | collect type *Roll* | rolling live view | **done**: works on the DL16 Plus with FPGA 222 (gap-free stream until STOP) |
| `0x13` | `StageTrigger` | multi-stage (parallel) trigger: stages with level and counter | DL32 only |
| `0x14` | `SerialTrigger` | clocked serial trigger | decoded; *verified* not working on the DL16 Plus |
| `0x15` + 1 byte | `Stop(mode)` | 0 = stop now, 1 = stop and upload what was recorded | sent without the byte; DL32 only per manual |
| `0x17` | `PWM` channels 2 and 3 | extra PWM outputs | DL32 only |
| `0x18` | `Exit` | tells the FPGA the host is closing | sent in the full re-arm as "TYPE_18" |

## 2. LED

Colours: **red = not connected, green = connected, blue = capturing** (off = power off / firmware
update). There is no LED command; the LED follows the FPGA power state: `0a 87 01` (wake,
`fpgaActive`) → green, `0a 87 00` (sleep, `fpgaDormancy`) → red, blue while a capture runs.
**Fixed 2026-12-02/03:** our boot ended with the sleep command, and the wake after it came at the
wrong moment, so the LED went red a few seconds after connecting. The driver now ends its connect
like ATK-Logic (wake 0.9 s after the sleep command, again 0.1 s later) and puts the FPGA to sleep
on close — see [hardware.md](hardware.md#indicator-led).

## 3. Acquisition features usable on the DL16 Plus

| Feature | Description | Our status |
|---------|-------------|------------|
| Long stream captures | stream mode at up to 320 Msample/s over all channels | **done** |
| Faster streaming on few channels | bandwidth is shared: 50 MS/s on ≤ 6 channels streams | **done** (`protocol.streams`) |
| Loop with interval | repeat captures with a pause between them | **done** (`interval_s` setting: one capture every N s, counted from capture start) |
| PWM restore on connect | re-sends active PWM settings after reconnecting | no |
| PWM sweep by editing | duty / frequency change while running | start again with new values |

## 4. Host-side features (no device support needed)

| Feature | Description | Our status |
|---------|-------------|------------|
| Glitch filter | per channel, drop pulses up to N sample periods | **done** |
| Waveform search | find edges / levels across channels within a time range | **done** |
| Protocol decoders | 208 bundled sigrok-style decoders (CAN, 1-Wire, JTAG, SWD, I²S, USB …) | UART, SPI, I²C; **CAN, 1-Wire, WS2812 done** |
| Decoder stacking, table export | decoder on decoder (I²C → EEPROM), export as table | CSV of annotations only |
| Raw binary export | `saveBinData` | **done** (`.bin`: uint16 LE per sample, bit n = channel n; `analysis.export_bin`) |
| Import into a channel | load a file into one channel | no |
| Session files | `.atkdl` with settings, labels and data | own `.npz` format |
| Time labels, multi-channel measurements | named markers and measurements that stay | cursors and hover measurement |
| Custom keyboard shortcuts, several sessions, demo mode | UI | partly |
| Online update check | app and firmware | no, on purpose |

## 5. Errors found in our own code

* **Fixed:** the identity was shown as "revision a, firmware 9.2". It is mode `a` (application; `b` =
  bootloader), MCU version 19, hardware version 2, level 1 = Plus.
* **Fixed:** the FPGA version (222) and model name in the `0x10` reply are now parsed.
* `CMD_START` is not a start command: it is `fpgaDormancy` with leftover bytes 8–15. (Name unchanged.)

## 6. Second pass (2026-12-02)

| Finding | Description | Use for us |
|---------|-------------|------------|
| `.atkdl` session files | zip: `<ch>/0-<k>.bin` = 1 MiB blocks of packed samples (LSB first; blocks without edges left out), `<ch>/channel.ini` = sample count (line 3), `set.ini` = acquisition (`setHz`, `setTime`, trigger position, channel enables), `vernier.ini` = markers, one file per decoder = sigrok decoder settings as JSON | **done**: `atk/atkdl.py`, web app, MCP `import_atkdl`, export |
| Vendor sample captures | `/opt/apps/atk-logic/test/`: CAN 500 k, WS2812, UART, I²C EEPROM, SPI flash, Modbus, DHT11, SWD, MIPI DSI, USB PD, PWM — real signals | **done**: in `data/vendor_samples/`, used by `tests/test_vendor_samples.py` and `tests/test_sigrok.py` |
| Embedded sigrok decoder engine | libsigrokdecode with its own Python 3.7 (`/opt/apps/atk-logic/atk_python`); the 208 decoders are standard sigrok `pd.py` files; `SIGROKDECODE_DIR` adds custom ones | **done**: `atk/sigrok.py` runs the installed sigrok decoders on our captures (web app, MCP, `.atkdl` import) |
| Stream status from the device | the receive thread logs "Stream over-capacity", "over-bandwidth" (data rate above the USB limit), "offset" frames (where uploaded buffered data belongs) and an end frame; on overflow the app crops and shows "only the last usable data" | **done**: status byte in the end frame, reported as "device memory overflow" (protocol.md §7.2) |
| Update server | `http://47.111.11.73/ATK-Prod/` — app and **firmware updates over plain HTTP** to a bare IP | security: an attacker on the network path could serve firmware; we never contact it |
| Second hardware variant | `USBControl` flag `+0x2e` switches to OUT endpoint `0x01` with interrupt transfers and a different update wait; QML: hardware version 1 on DL16 has no PWM | our driver assumes bulk `0x02`/`0x81` (our unit: HW 2); other units may need the other path |
| Several analyzers at once | `USBServer` binds devices to USB ports (`BindingPort`, `DeviceToFile`) so each keeps its settings | **done**: `ATK(device=…)`, web app `--device` |
| App settings | "use memory file" (keeps capture data in a file instead of RAM), show FPS, high resolution, Linux memory limit, decoder log level, UI zoom — all in the settings page, not hidden | — |

## 7. How firmware updates arrive

Read from the code only (`ConnectDevice`, `ThreadDownload`, `USBControl`); nothing was downloaded
or sent to the device.

1. **Version check.** On connect, the app fetches a text file over plain HTTP from
   `http://47.111.11.73/ATK-Prod/` — `Version_Hardware_<…>.txt` (variants `Version_Hardware_2_…`
   for hardware version 2 and `Version_Hardware_DL32_…`; the app itself uses `Version_<…>.txt`).
   The reply is parsed with
   `##version##<versions>##<x.y>##<x.y>##` `##info##<release notes>##` `##url##<links>##urlend##`.
   If it lists a newer firmware than the device reports (MCU 19 / FPGA 222 here), the app offers
   *Device → Update*.
2. **Download.** The images are fetched from the same server, again over plain HTTP:
   `logic_mcu.atk` / `logic_fpga.atk` (hardware version 1), `logic_mcu_2.atk` / `logic_fpga_2.atk`
   (hardware version 2, our unit) or `logic_fpga_dl32.atk`.
3. **Bootloader.** `0a 80 "ATK-LOGIC-ANALYZER"` restarts the MCU into its bootloader. The
   device re-enumerates. Its identity then reports mode `b` (bootloader) and its bootloader
   version.
4. **Flashing**, separately for FPGA and MCU:
   - Start: `0a 85 "ATK-LOGIC-ANALYZER-FPGA-V1"` (FPGA) or `0a 82 "ATK-LOGIC-ANALYZER-MCU-V1"` (MCU).
     The device must answer `0a <cmd> 01`. The app polls 6 × 50 ms for that.
   - Data: `0a 86` (FPGA) or `0a 83` (MCU) + length (u16) + **256 bytes** + `0b` per packet
     (64 bytes on the interrupt-endpoint hardware). Each packet is acknowledged the same way.
   - After the last packet the app waits 5 s (FPGA) or 1 s (MCU).
5. **Restart.** `0a 84` reboots the MCU into the new firmware.

**Integrity:** we found no checksum, hash or signature check on the downloaded image in the
app; any check would have to happen in the device. Together with plain HTTP to a fixed IP,
anyone who can intercept or redirect that traffic can supply firmware. If the process is
interrupted between step 3 and 5 the device stays in bootloader mode (identity `b`); the app
recognises that mode and reports the bootloader version, so it can likely flash it again (untested).
Our driver refuses to boot a device in that mode.

## 8. Third pass (2026-12-02)

| Finding | Description | Use for us |
|---------|-------------|------------|
| ATK-Logic's own decoders | `/opt/apps/atk-logic/decoders`: 208 sigrok decoders, 96 more than libsigrokdecode 0.5.3 (MIPI DSI, MIPI RFFE, SDIO, QSPI, eMMC, TPM, PS/2, SBUS, UFCS, …), modified: Chinese option texts, other row names, an extra **"ATK signs"** row with drawing hints for their UI (colours, sample-point marks) | **done**: `atk.sigrok` adds the 85 that load after the standard set and drops the UI hints; MIPI DSI on the vendor sample decodes |
| Older `.atkdl` variant | `channel.ini` as `key=value`: `SamplingFrequency`, `SamplingDepth`, `TriggerSamplingDepth`, `CollectDate`, `TriggerDate` (read by `importDataToChannel`) | **resolved**: no old format — these keys are in the root `channel.ini` of every file; now read and written |
| Import a channel from another session | *Import project channel to channel*: copies one channel of another `.atkdl` (same sample rate) into the current capture | **done**: copy a channel between captures (web app, MCP `copy_channel`) |
| Exports | raw samples as CSV (header `; Channels (…)`, `; Sample rate:`, `; Sample count:`, `; Sampling time:`, choosable columns), raw `.bin`, decoder table CSV, protocol data, `.atkdl` | **done**: per-change sample CSV in the same layout, besides `.sr`, `.vcd`, `.bin`, decoded CSV, `.atkdl` |
| Measurements | frequency, period, duty, edge count, time between labels; cross-channel measurement; labels that move together ("vernier linkage") | ours: hover/cursor measurement, stats per channel |
| Firmware checks on connect | FPGA version ≤ 120 or ≤ 221 on DL16 hardware 1/2 takes a separate path (probably forced update); a DL32 variant uses a channel offset of 8; a second version field (1108 here, compared with 1118) selects how the model name is read | — |
| USB descriptors | manufacturer "ATK", product "ATK-Logic-Analyzer", serial **"ATK22"** — likely the same on every unit, which is why the vendor binds devices to USB ports | explains our `--device` by USB location |

## 9. Firmware images (downloaded 2026-12-02)

The update files are public: `http://47.111.11.73/ATK-Prod/ATK-Logic/<file>`. The server now
**redirects to `https://www.openedv.com/ATK-Prod/ATK-Logic/`** (ALIENTEK's forum site), so today the
download is HTTPS. Whether this ATK-Logic version follows that redirect is not verified (Qt 5 does
not by default). The version files are per language: `Version_Hardware_2_en_US.txt` (DL16 hardware
version 2), `Version_Hardware_en_US.txt` (hardware 1), `Version_Hardware_DL32_en_US.txt`.

| File | Version | Date | Note | SHA-256 (start) |
|------|---------|------|------|-----------------|
| `logic_mcu.atk` (= `logic_mcu_2.atk`) | MCU 19 | | 30 424 B | `49407d712157bbea` |
| `logic_fpga.atk` | FPGA 222 (hardware 2, **our unit**) | 2025-04-28 | "Support roll mode" | `009bca1d7ffb401d` |
| `logic_fpga_2.atk` | FPGA 119 | 2023-12-14 | "Modify the internal impedance value of DDR" | `9e6ac03e749f6667` |
| `logic_fpga_dl32.atk` | DL32: MCU 10, FPGA 134 | 2024-11-05 | "Fixed inaccurate tick marks in buffer stream" | `a4e3680c0d5f03f9` |

(Hardware 1 lists FPGA 121, also "Support roll mode".) The files are not in this repository.

* **MCU image: encrypted.** Entropy 7.9 bit/byte; it decodes as RISC-V or ARM Thumb no better
  than random data and contains no return instructions. It repeats with a period of 4 bytes (a
  table of even addresses around 0x0003C000 shows through), but a repeating XOR key does not
  decrypt it. The device's bootloader decrypts it while flashing; without that bootloader (it
  stays in the chip) the code can't be read. USB VID 0x1a86 is WCH, so the MCU is probably a WCH
  CH32 part.
* **FPGA image: unrecognised format.** Mostly zero bytes with single bits set, like a
  configuration bitstream, but no sync word of Xilinx, Gowin, Lattice, Anlogic or Altera, also not
  under any single-byte XOR. Recovering logic (e.g. what "sleep" switches off) from it is not
  practical.
* **Roll mode on the DL16:** FPGA 222 brings "Support roll mode" for the DL16, and in ATK-Logic's
  UI the line that disabled the *Roll* button on non-DL32 devices is commented out
  (`// disableButton: sessionSeries_===1?"":button4`). The manual's "DL32 only" predates this.
  Roll is collect type 3, i.e. the second trailer byte of the `0x12` trigger command (§1).
