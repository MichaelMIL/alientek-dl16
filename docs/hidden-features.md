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
| `0x12` trailer byte 2 | collect type *Roll* | rolling live view | always 0; DL32 only |
| `0x13` | `StageTrigger` | multi-stage (parallel) trigger: stages with level and counter | DL32 only |
| `0x14` | `SerialTrigger` | clocked serial trigger | decoded; *verified* not working on the DL16 Plus |
| `0x15` + 1 byte | `Stop(mode)` | 0 = stop now, 1 = stop and upload what was recorded | sent without the byte; DL32 only per manual |
| `0x17` | `PWM` channels 2 and 3 | extra PWM outputs | DL32 only |
| `0x18` | `Exit` | tells the FPGA the host is closing | sent in the full re-arm as "TYPE_18" |

## 2. LED

There is **no LED command**: no function, string or UI element controls it. The manual's colours
(red disconnected, green connected, blue capturing, off during firmware update) follow the device
state. `fpgaActive` / `fpgaDormancy` might therefore change it (untested).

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
