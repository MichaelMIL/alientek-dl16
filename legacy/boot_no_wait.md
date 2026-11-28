# boot.py — `--no-wait` Mode & Full Communication Reference

## Overview

`boot.py` implements the 6-phase USB boot sequence for the ATK Logic Analyzer (VID:PID `0x1a86:0xffcc`). By default it waits for a replug event. The `--no-wait` flag skips that and uses whatever device is already connected.

```bash
sudo python3 boot.py           # wait for replug
sudo python3 boot.py --no-wait # use already-connected device
```

---

## `--no-wait` Flag

### What changes

| Behavior | Normal mode | `--no-wait` mode |
|----------|------------|-----------------|
| Device discovery | `wait_for_device()` — polls until a *new* bus/address appears | `get_connected_device()` — finds any device with matching VID:PID |
| `open_device()` call | `gentle=False` | `gentle=True` |

### `gentle=True` in `open_device()`

When `gentle=True`, two steps are **skipped**:

1. `dev.set_configuration(1)` — does not re-enumerate the device (avoids resetting FPGA state)
2. `dev.clear_halt(EP_OUT)` / `dev.clear_halt(EP_IN)` — does not reset endpoint halt bits
3. The 1-second post-open sleep is also skipped

This matters because the device only enters a readable state after the ATK software has uploaded FPGA firmware. Sending `set_configuration` after that would reset the device and lose that initialized state.

The kernel driver detach loop (`detach_kernel_driver`) still runs in gentle mode so the interface can be claimed.

---

## Communication Architecture

### Endpoints

| Endpoint | Direction | Type | Use |
|----------|-----------|------|-----|
| `EP 0x02` | OUT (host → device) | BULK | Commands |
| `EP 0x81` | IN  (device → host) | BULK | Responses |

### Background Reader Thread

The `Reader` class runs a daemon thread that keeps a USB `read()` permanently queued on `EP_IN`. This is critical because the device responds within ~17µs of receiving a write — the IN URB must already be in-flight inside the kernel before the write completes, or the response packet is lost.

```
Main thread          Reader thread
    |                     |
    |   write(EP_OUT) ──► |  read(EP_IN) ← already pending in kernel
    |                     |  ← device responds ~17µs after write
    |   read_one() ◄──────|  packet placed in Queue
```

All received packets go into a `queue.Queue`. The main thread consumes them via:
- `read_one(timeout_s)` — one packet or timeout
- `drain(label, max_quiet)` — collects packets until `DRAIN_QUIET` (12) consecutive non-data events

---

## 6-Phase Boot Sequence

### Pre-drain (before Phase 2)

Before any command is sent, the reader drains whatever is already on the bus. If ATK software ran earlier in the power cycle, the device may still be streaming stale capture data. This flush prevents stale packets from being misidentified as probe responses.

---

### Phase 1 — USB Enumeration (OS-handled)

Performed automatically by the Linux USB stack on plug-in:
- `GET_DESCRIPTOR` × 7 (device, config, string descriptors)
- `SET_CONFIGURATION 1`

`boot.py` does not touch control EP0 directly.

---

### Phase 2 — Device Probe

**Goal:** Determine whether the device firmware is ready to respond.

**Command sent:** `CMD_PROBE` — 510 bytes

```
Byte offset:  0     1     2     3     4     5     6     7     8–509
Value:        0x0A  0x81  0x0B  0x00  0x00  0x00  0x00  0x00  0x00...
              ^^^^  ^^^^
              magic class=device-level
```

Only bytes [0–7] are meaningful to the device. Bytes [8–509] are zero-padded (in the original ATK captures they contain host kernel pointer garbage, which the device ignores).

**Expected responses:**

| Response | Meaning |
|----------|---------|
| 512 bytes all `0xFF` | Device not ready — retry (up to `MAX_FF_POLLS` = 14 times) |
| `0x0A 0x81 0x01 0x61 ...` | Device ready — identity packet |

On each retry the code sleeps 100ms and re-sends `CMD_PROBE`.

---

### Phase 3 — Identity Parsing

The device's response to `CMD_PROBE` (once ready) is parsed by `parse_identity()`:

```
Offset  Field       Example   Notes
------  ----------  -------   -----
[0]     magic       0x0A      Always 0x0A
[1]     cmd         0x81      Device-level class
[2]     status      0x01      
[3]     revision    0x61      ASCII 'a'
[4]     —           0x01      
[5]     fw_major    0x09      Firmware 9.2
[6]     fw_minor    0x02      
[7]     —           0x00      
[8]     n_ifaces    0x??      Number of interfaces
```

Observed values are **static across all sessions**: Revision=`a`, FW=`9.2`. Only `n_ifaces` may vary.

---

### Phase 4 — Channel Configuration

**Goal:** Configure the two capture channels.

Two commands are sent back-to-back (no response read between them):

```
CMD_CFG_0:  0x0A  0x87  0x00  0x0B  0x00  0x00  0x00  0x00  [zeros × 502]
CMD_CFG_1:  0x0A  0x87  0x01  0x0B  0x00  0x00  0x00  0x00  [zeros × 502]
            ^^^^  ^^^^  ^^^^
            magic class  channel index (0 or 1)
                  ^^^^
                  0x87 = channel-level class
```

After both writes, the reader drains responses. Typically 2 ACK packets arrive, followed by a ~100ms silence.

---

### Phase 5 — FPGA Configuration

**Goal:** Upload FPGA register values and receive a capability descriptor.

**Command sent:** `CMD_FPGA` — 2048 bytes, structured as four 512-byte blocks:

```
Block  Offset   Header bytes          Value    Meaning
-----  ------   -------------------   ------   -------
  0      0      00 00 0A 10 [×508]    0x0A10   FPGA config type
  1    512      00 00 01 0B [×508]    0x010B   267
  2   1024      00 00 38 DD [×508]    0x38DD   14557
  3   1536      00 00 3A C2 [×508]    0x3AC2   15042
```

2048-byte command format: `[00 00] [type] [param] [zeros...]`
- `type 0x10` = FPGA config
- `type 0x17` = capture parameter (used in Phase 6)

The reader is switched to `read_size=2048` before this write to match the larger response packets.

**Expected response** — parsed by `parse_capability()`:

```
Offset  Field        Example   Notes
------  ----------   -------   -----
[0]     magic        0x0A      
[1]     type         0x02      
[2]     sub_type     0x10      
[3]     status       0x02      
[4]     item_count   0x36      54 items
[1538–1539] fw_tag   "L1"      Firmware tag string
```

The drain loop exits immediately on receiving this packet — it does not wait out the full quiet window, because the device may follow it with a flood of stale capture-data packets that would cause a long delay.

A second residual drain then flushes any remaining stale packets before Phase 6.

---

### Phase 6 — Capture Parameters + Start

**Goal:** Configure capture settings and arm the trigger.

Three commands are sent:

#### CMD_PARAM_EF and CMD_PARAM_C9 (fire-and-forget)

Both are 2048 bytes with type `0x17` (capture parameter):

```
CMD_PARAM_EF:  00 00 0A 17 EF  [zeros × 2043]
CMD_PARAM_C9:  00 00 0A 17 C9  [zeros × 2043]
```

No IN read is performed between these two writes.

#### CMD_START

510 bytes. Byte[8] is **session-dependent** (`0xF0` or `0xE0` — the only non-static value in the entire protocol):

```
Offset:  0     1     2     3     4     5     6     7     8         9–15        16–509
Value:   0x0A  0x87  0x00  0x0B  0x00  0x00  0x00  0x00  0xF0/0xE0  0x00 0x00 0x01 0x00 0x08 0x00 0x00  zeros
                                                          ^^^^^^^^^^
                                                          trigger mode (session-dependent)
```

**Accepted response** — either of:
- A capability packet (`0x0A 0x02 ...`) echoed back
- A channel-level ACK: `0x0A 0x87 XX YY` — device acknowledged CMD_START

If any packet in the final drain matches either pattern, `result["accepted"] = True` and the device is armed and ready to capture.

---

## Response Validation Summary

| Function | Detects |
|----------|---------|
| `is_not_ready(data)` | First 8 bytes all `0xFF` → device not initialized |
| `parse_identity(data)` | Phase 3 identity packet (`0x0A 0x81 ...`) |
| `parse_capability(data)` | Phase 5/6 capability packet (`0x0A 0x02 ...`) |
| `is_accepted(p)` in Phase 6 | Capability echo OR `0x0A 0x87` channel ACK |

---

## Full Command Sequence At a Glance

```
Direction  Size    Name           Phase  Notes
---------  ------  -------------  -----  -----
OUT        510B    CMD_PROBE      2      Repeated up to 14× until non-0xFF response
IN         512B    identity       3      0A 81 01 61 ... (static)
OUT        510B    CMD_CFG_0      4      Channel 0 config
OUT        510B    CMD_CFG_1      4      Channel 1 config
IN         512B    ch_ack × 2    4      2 ACK packets
OUT        2048B   CMD_FPGA       5      FPGA register upload
IN         2048B   capability     5      0A 02 10 02 36 ... fw_tag="L1"
OUT        2048B   CMD_PARAM_EF   6      Capture param (fire-and-forget)
OUT        2048B   CMD_PARAM_C9   6      Capture param (fire-and-forget)
OUT        510B    CMD_START      6      Byte[8] = 0xF0 or 0xE0
IN         512B    start_ack      6      Capability echo or 0A 87 channel ACK
```

---

## Known Issue: Reads Time Out Without ATK Pre-initialization

If the ATK software has **not** run at least once since the device was powered on, all IN reads time out — the device NAKs every bulk IN request. This is because the FPGA firmware is not loaded until the ATK software performs an undocumented initialization step (likely a vendor-specific control transfer or a separate FPGA bitstream upload not yet captured).

**Workaround:**
1. Run `/opt/apps/atk-logic/ATK-Logic` with the device plugged in
2. Once the device appears connected in the ATK app, close the app
3. Run `sudo python3 boot.py --no-wait` immediately (without replugging)

The `--no-wait` + `gentle=True` combination preserves the FPGA-initialized state across the handoff from ATK software to `boot.py`.
