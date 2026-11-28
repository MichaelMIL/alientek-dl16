# ATK Logic Analyzer — USB Boot Sequence Protocol
**Device:** 0x1a86:0xffcc  
**Endpoints:** EP0x02 BULK OUT (commands), EP0x81 BULK IN (responses)

---

## Overview

The boot sequence consists of 6 phases from USB plug-in to capture-ready state.  
Total duration: ~1.07 seconds.

```
Phase 1  USB Enumeration          ~3ms       Control EP0 only
Phase 2  Device Probe + Polling   ~110ms     First bulk command; device returns 0xFF until ready
Phase 3  Identity Handshake       <1ms       Device returns firmware version + FPGA map
Phase 4  Channel Configuration    ~100ms     Two per-channel config commands + two responses
Phase 5  FPGA Configuration       ~300ms     2048-byte config upload; device returns capabilities
Phase 6  Capture Parameters       ~30ms      Two param writes + final config; device echoes caps
```

---

## Packet Format

### Short Command (510 bytes, HOST → DEVICE, EP 0x02)

```
Offset  Len  Field
------  ---  -----
0       1    Magic: always 0x0A
1       1    Command class: 0x81=device-level, 0x87=channel-level
2       1    Channel index (0x87 cmds) or sub-opcode (0x81 cmds)
3       1    Sub-command: 0x0B = probe/configure
4–7     4    Context bytes (varies; often 0x00)
8–509  502   Host driver struct (kernel memory pointers — device ignores these)
```

### Long Command (2048 bytes, HOST → DEVICE, EP 0x02)

```
Offset  Len  Field
------  ---  -----
0–1     2    Padding: 0x00 0x00
2       1    Magic: always 0x0A
3       1    Command type: 0x10=FPGA config, 0x17=capture parameters
4       1    Parameter value
5–2047  -    Padding: all 0x00
```

### Short Response (512 bytes, DEVICE → HOST, EP 0x81)

```
Offset  Len  Field
------  ---  -----
0       1    Magic: always 0x0A
1       1    Echoed command class
2       1    Channel or sequence number
3       1    Status: 0x61=identity, 0x01=first response, 0x02=second response
4–63   60    Padding / fill (repeats status byte)
64–79  16    FPGA register address 1 + value
80–95  16    FPGA register address 2 + value
...         (8-byte aligned entries continue)
```

### Long Response (2048 bytes, DEVICE → HOST, EP 0x81)

```
Offset  Len   Field
------  ----  -----
0       1     Magic: 0x0A
1       1     Response type: 0x02
2       1     Sub-type: 0x10
3       1     Status: 0x02 = accepted
4       1     Item count: 0x36 (54 items)
5–511   -     Padding: 0x00
512–519 8     Block 2 header: 0D 00 16 0B 0B 00 00 00
520–1023 -    Padding: 0x00
1024–1031 8   Block 3 header: FF 00 08 44 00 00 00 00
1032–1535 -   Padding: 0x00
1536–1543 8   Block 4 header: 01 02 4C 31 00 00 00 00  ("L1" firmware version)
1544–2047 -   Padding: 0x00
```

### "Not Ready" Response

```
512 bytes of 0xFF — device is still booting; retry the command.
```

---

## Phase 1: USB Enumeration (Control, EP0)

Standard USB enumeration. No vendor-specific traffic.

| # | Direction        | Request                    | Length | Notes                          |
|---|------------------|----------------------------|--------|--------------------------------|
| 1 | HOST → DEVICE    | GET_DESCRIPTOR Device      | 0      | bDescriptorType=0x01, wLen=18  |
| 2 | DEVICE → HOST    | Device Descriptor          | 18     | VID=0x1a86, PID=0xffcc         |
| 3 | HOST → DEVICE    | GET_DESCRIPTOR Config      | 0      | bDescriptorType=0x02, wLen=9   |
| 4 | DEVICE → HOST    | Config Descriptor (header) | 9      | wTotalLength=32                |
| 5 | HOST → DEVICE    | GET_DESCRIPTOR Config      | 0      | bDescriptorType=0x02, wLen=32  |
| 6 | DEVICE → HOST    | Config Descriptor (full)   | 32     | 1 interface, 2 bulk endpoints  |
| 7 | HOST → DEVICE    | GET_DESCRIPTOR String 0    | 0      | Language ID list               |
| 8 | DEVICE → HOST    | String 0                   | 4      | LANGID=0x0409 (English)        |
| 9 | HOST → DEVICE    | GET_DESCRIPTOR String 2    | 0      | iProduct                       |
|10 | DEVICE → HOST    | String 2                   | 38     | 18-char product name           |
|11 | HOST → DEVICE    | GET_DESCRIPTOR String 1    | 0      | iManufacturer                  |
|12 | DEVICE → HOST    | String 1                   | 8      | 3-char manufacturer string     |
|13 | HOST → DEVICE    | GET_DESCRIPTOR String 3    | 0      | iSerialNumber                  |
|14 | DEVICE → HOST    | String 3                   | 12     | 5-char serial string           |
|15 | HOST → DEVICE    | SET_CONFIGURATION 1        | 0      | Activates bulk endpoints       |
|16 | DEVICE → HOST    | SET_CONFIGURATION ACK      | 0      | Zero-length status packet      |
|17 | HOST → DEVICE    | GET_DESCRIPTOR String 1    | 0      | Repeated by OS/udev            |
|18 | DEVICE → HOST    | String 1                   | 8      | Same 3-char manufacturer       |

**Full Config Descriptor (32 bytes):**
```
09 02 20 00 01 01 00 80 fa  — Configuration: 1 interface, 500mA, bus-powered
09 04 00 00 02 ff ff ff 00  — Interface 0: 2 endpoints, class=vendor-specific
07 05 81 02 00 02 00        — Endpoint 0x81: BULK IN,  wMaxPacketSize=512
07 05 02 02 00 02 00        — Endpoint 0x02: BULK OUT, wMaxPacketSize=512
```

---

## Phase 2: Device Probe + Polling

The host sends an identify/probe command on EP0x02 immediately after enumeration.  
The device is not yet ready and returns 0xFF packets on EP0x81.  
The host retries after ~12 polls and a 100ms timeout.

### HOST → DEVICE: Probe Command (CMD_INIT)
```
EP:     0x02 BULK OUT
Length: 510 bytes
Header: 0A 81 0B 00 00 00 00 00
```

### DEVICE → HOST: Not-Ready Response (×12, then timeout)
```
EP:      0x81 BULK IN
Length:  512 bytes
Payload: FF FF FF FF ... (all 0xFF, 512 bytes)
Meaning: Device firmware not yet initialized — retry
```

**After 12× 0xFF responses and one 100ms timeout, the host resends CMD_INIT.**

---

## Phase 3: Identity Handshake

On the retry, the device firmware has finished booting and returns its identity.

### HOST → DEVICE: Probe Retry (CMD_INIT retry)
```
EP:     0x02 BULK OUT
Length: 510 bytes
Header: 0A 81 0B 00 00 00 00 00  (identical to Phase 2)
```

### DEVICE → HOST: Identity Response ✦ STATIC
```
EP:      0x81 BULK IN
Length:  512 bytes

Offset  Value           Meaning
------  -----           -------
0       0A              Magic
1       81              Echoes command class 0x81
2       01              Status = OK
3       61              Board revision code ('a')
4       01              Field 1
5       09              Firmware version major = 9
6       02              Firmware version minor = 2
7       00              Reserved
8       01              bNumInterfaces = 1
9–63    00              Reserved/padding
64–79   20 00 20 F4 ...  FPGA register 0xF42000
72–79   20 00 02 F4 ...  FPGA register 0xF40200
80–87   00 00 00 02 ...  Value = 2
88–95   00 00 2C F4 ...  FPGA register 0xF42C00
96–103  00 00 2E F4 ...  FPGA register 0xF42E00
112–119 00 00 00 01 ...  Value = 1
128–135 00 00 00 0C ...  Value = 12
```

This response is **identical across all boot sessions** — it is static firmware data.  
Firmware version: 9.2, board revision 'a'.

---

## Phase 4: Channel Configuration

Two channel commands are sent back-to-back (channel 0 then channel 1, 13µs apart).  
The device sends two response packets per channel config.

### HOST → DEVICE: Channel 0 Config (CMD_CFG_0)
```
EP:     0x02 BULK OUT
Length: 510 bytes
Header: 0A 87 00 0B ...
        ^^  ^^ ^^ ^^
        |   |  |  +-- Sub-command 0x0B
        |   |  +----- Channel 0
        |   +-------- Command class 0x87 (channel-level)
        +------------ Magic
```

### HOST → DEVICE: Channel 1 Config (CMD_CFG_1)
```
EP:     0x02 BULK OUT
Length: 510 bytes
Header: 0A 87 01 0B ...   (byte[2] = 0x01 for channel 1)
```

### DEVICE → HOST: Channel Config Response #1 ✦ STATIC
```
EP:      0x81 BULK IN
Length:  512 bytes

Offset  Value           Meaning
------  -----           -------
0       0A              Magic
1       87              Echoes command class 0x87
2       01              Channel 1 (last channel configured)
3       01              Sequence = 1 (first response packet)
4–63    01              Fill pattern (repeats sequence byte)
64–71   20 00 22 F4 ... FPGA register 0xF42200
72–79   20 00 04 F4 ... FPGA register 0xF40400
80–87   00 00 00 0A ... Value = 10 (sample rate index)
88–95   00 00 20 F4 ... FPGA register 0xF42000
96–103  00 00 2E F4 ... FPGA register 0xF42E00
116–123 00 00 00 01 ... Value = 1
132–139 00 00 00 0D ... Value = 13
```

### DEVICE → HOST: Channel Config Response #2 ✦ STATIC
```
EP:      0x81 BULK IN
Length:  512 bytes

Offset  Value           Meaning
------  -----           -------
0       0A              Magic
1       87              Echoes command class 0x87
2       01              Channel 1
3       02              Sequence = 2 (second response packet)
4–63    02              Fill pattern
64–71   20 00 24 F4 ... FPGA register 0xF42400
72–79   20 00 06 F4 ... FPGA register 0xF40600
80–87   00 00 00 08 ... Value = 8 (sample rate index, decremented)
88–95   00 00 20 F4 ... FPGA register 0xF42000
96–103  00 00 22 F4 ... FPGA register 0xF42200
```

**Third IN read times out** (100ms) — the device sends exactly 2 response packets.

FPGA register addresses increment by 0x200 per response: 0xF42000 → 0xF42200 → 0xF42400.

---

## Phase 5: FPGA Configuration Upload

A 2048-byte command writes four FPGA register values.  
The device responds with its full capability descriptor (also 2048 bytes).

### HOST → DEVICE: FPGA Config (CMD_FPGA) ✦ STATIC
```
EP:      0x02 BULK OUT
Length:  2048 bytes

Offset  Value              Meaning
------  -----              -------
0       00 00 0A 10        Magic 0x0A, type 0x10 (FPGA config), value = 0x0000
4–511   00...              Padding
512     00 00 01 0B        Value = 0x010B = 267
516–1023 00...             Padding
1024    00 00 38 DD        Value = 0x38DD = 14557
1028–1535 00...            Padding
1536    00 00 3A C2        Value = 0x3AC2 = 15042
1540–2047 00...            Padding
```

Each non-zero value is at a 512-byte boundary — one FPGA register per block.

### DEVICE → HOST: Capability Descriptor ✦ STATIC
```
EP:      0x81 BULK IN
Length:  2048 bytes

Offset  Value              Meaning
------  -----              -------
0       0A                 Magic
1       02                 Response type: capability
2       10                 Sub-type
3       02                 Status: accepted
4       36                 Item count = 54
5–511   00...              Padding
512     0D 00 16 0B        Block 2: values 13, 0, 22, 11
516     0B 00 00 00        Value = 11
517–1023 00...             Padding
1024    FF 00 08 44        Block 3: values 255, 0, 8, 68
1028–1535 00...            Padding
1536    01 02 4C 31        Block 4: 0x01, 0x02, 'L', '1'  → firmware tag "L1"
1540–2047 00...            Padding
```

This response is **identical across all boot sessions**.

---

## Phase 6: Capture Parameter Configuration

Two fire-and-forget parameter writes followed by a final "start" command.

### HOST → DEVICE: Parameter A (CMD_PARAM_EF) ✦ STATIC
```
EP:      0x02 BULK OUT
Length:  2048 bytes
Payload: 00 00 0A 17 EF 00 00 00  [then 2040 bytes of 0x00]
         ^^  ^^ ^^ ^^
         |   |  |  +-- Command type 0x17 (capture parameter)
         |   |  +----- Magic 0x0A
         |   +-------- Padding
         +------------ Parameter value = 0xEF (239) — trigger/depth setting A
```

No IN read is queued after this — fire and forget.

### HOST → DEVICE: Parameter B (CMD_PARAM_C9) ✦ STATIC
```
EP:      0x02 BULK OUT
Length:  2048 bytes
Payload: 00 00 0A 17 C9 00 00 00  [then 2040 bytes of 0x00]
                  ^^ ^^
                  |  +-- Parameter value = 0xC9 (201) — trigger/depth setting B
                  +----- Same command type 0x17
```

No IN read queued. Sent 23µs after Parameter A.

### HOST → DEVICE: Start Capture (CMD_START) ⚠ SESSION-DEPENDENT
```
EP:     0x02 BULK OUT
Length: 510 bytes
Header: 0A 87 00 0B 00 00 00 00 [xx] 00 00 01 00 08 00 00 ...
                               ^^
                               Byte[8]: 0xF0 or 0xE0 depending on session
                               Bit 4 difference — trigger mode or sample depth
```

Byte[8] is the only protocol-meaningful difference between the two captured sessions:
- Session 1: `0xF0` = `1111_0000`
- Session 2: `0xE0` = `1110_0000`
- Differing bit: bit 4 — likely a trigger mode flag or memory depth selector

### DEVICE → HOST: Configuration Accepted ✦ STATIC
```
EP:      0x81 BULK IN
Length:  2048 bytes
Payload: identical to Phase 5 capability descriptor
         (0A 02 10 02 36 00 ... 0D 00 16 0B ... FF 00 08 44 ... 01 02 4C 31 ...)
```

The device echoes the capability descriptor as a "settings applied" acknowledgment.  
**Boot sequence complete. Device is now ready for capture.**

---

## Complete Boot Sequence (Bulk Transfers Only)

```
Step  Direction      EP    Len   Header / Notes
----  ---------      ----  ----  ------
1     HOST→DEVICE    0x02  510   0A 81 0B 00 — probe command
      (×12)
      DEVICE→HOST    0x81  512   FF FF FF ... — not ready, retry
      (timeout 100ms)
2     HOST→DEVICE    0x02  510   0A 81 0B 00 — probe retry
      DEVICE→HOST    0x81  512   0A 81 01 61 01 09 02 ... — identity (STATIC)
3     HOST→DEVICE    0x02  510   0A 87 00 0B — channel 0 config
      HOST→DEVICE    0x02  510   0A 87 01 0B — channel 1 config (13µs later)
      DEVICE→HOST    0x81  512   0A 87 01 01 ... — ch config response 1 (STATIC)
      DEVICE→HOST    0x81  512   0A 87 01 02 ... — ch config response 2 (STATIC)
      (timeout 100ms)
4     HOST→DEVICE    0x02  2048  00 00 0A 10 ... — FPGA config (STATIC)
      DEVICE→HOST    0x81  2048  0A 02 10 02 36 ... — capabilities (STATIC)
5     HOST→DEVICE    0x02  2048  00 00 0A 17 EF ... — param A (STATIC)
      HOST→DEVICE    0x02  2048  00 00 0A 17 C9 ... — param B (STATIC)
      HOST→DEVICE    0x02  510   0A 87 00 0B [f0|e0] ... — start (session-dependent)
      DEVICE→HOST    0x81  2048  0A 02 10 02 36 ... — accepted (STATIC)
```

---

## Timing

```
Event                               Time (from plug-in)
-----                               -------------------
USB enumeration complete            t + 3ms
First bulk command sent             t + 523ms   (OS + app startup delay)
Device ready (identity response)    t + 633ms
Channel config complete             t + 733ms   (100ms timeout)
FPGA config complete                t + 1033ms  (300ms processing)
Boot sequence complete              t + 1063ms
```

---

## Notes

1. **Host memory pointers in 510-byte commands** — bytes [8–509] contain Linux kernel virtual
   addresses from the driver's internal data structures. The device firmware ignores them
   entirely. Only bytes [0–7] carry the actual command.

2. **0xFF polling** — the device returns 512 bytes of `0xFF` while its internal firmware/FPGA
   is still initializing. The host polls up to 12 times before retrying. A production driver
   should retry with exponential backoff up to ~200ms.

3. **FPGA register map** — addresses follow the pattern `0xF4xxxx` with 0x200-byte spacing.
   The capability descriptor at Phase 5 maps 4 blocks of registers. The "L1" tag at offset
   0x600 identifies the FPGA bitstream version.

4. **Session-variable byte** — only byte[8] of the final CMD_START command varies between
   sessions (`0xF0` vs `0xE0`). All other device-meaningful bytes are identical across sessions.
