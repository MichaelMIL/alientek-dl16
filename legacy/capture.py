"""
capture.py — Live capture from ATK Logic Analyzer

Usage:
  python3 capture.py [--packets N]   (default: 10 packets after trigger)

Workflow:
  1. Launch ATK-Logic to init FPGA, then SIGKILL it
  2. Run full boot sequence
  3. Read N data packets after CMD_START
  4. Decode 16-channel samples and print a waveform summary
"""

import os, sys, signal, subprocess, time, struct, argparse
import usb.core, usb.util, usb.backend.libusb1
sys.path.insert(0, os.path.dirname(__file__))
import boot

ATK_BIN        = "/opt/apps/atk-logic/ATK-Logic"
ATK_LIBS       = "/opt/apps/atk-logic/lib"
CONNECT_MARKER = "设备连接成功"
ATK_TIMEOUT    = 30    # s

# --- Packet structure (Phase 7 live stream) ---
# 16384B per packet: 2-byte header (0a 01 or 0a 04) + 16382 bytes of sample data
# Each sample = 2 bytes (little-endian uint16), one bit per channel (16 channels)
PKT_HEADER_SIZE  = 2
PKT_SIZE         = 16384
BYTES_PER_SAMPLE = 2
SAMPLES_PER_PKT  = (PKT_SIZE - PKT_HEADER_SIZE) // BYTES_PER_SAMPLE  # 8191
N_CHANNELS       = 16

# Packet types: 0x01 = data, 0x04 = sync frame (first in burst)
DATA_PKT_TYPES = (0x01, 0x04)


def is_data_packet(pkt: bytes) -> bool:
    return len(pkt) >= 2 and pkt[0] == 0x0A and pkt[1] in DATA_PKT_TYPES


def decode_packet(pkt: bytes) -> list[int]:
    """Return list of uint16 sample values from one 16KB data packet."""
    payload = pkt[PKT_HEADER_SIZE:]
    return list(struct.unpack_from(f"<{len(payload)//2}H", payload))


def channel_bit(sample: int, ch: int) -> int:
    """Extract the bit for channel ch (0-based) from a 16-bit sample."""
    return (sample >> ch) & 1


def waveform_summary(all_samples: list[int], ch: int, width: int = 120) -> str:
    """ASCII waveform for a single channel, down-sampled to `width` chars."""
    step = max(1, len(all_samples) // width)
    line = ""
    for i in range(0, len(all_samples), step):
        line += "▄" if channel_bit(all_samples[i], ch) else " "
        if len(line) >= width:
            break
    return line


def launch_atk():
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = ATK_LIBS
    proc = subprocess.Popen(
        [ATK_BIN], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=env, text=True, bufsize=1,
    )
    deadline = time.monotonic() + ATK_TIMEOUT
    while time.monotonic() < deadline:
        line = proc.stdout.readline().rstrip()
        if CONNECT_MARKER in line:
            print(f"  ATK: {line}")
            return proc
        if proc.poll() is not None:
            break
    proc.kill(); proc.wait()
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--packets", type=int, default=10,
                        help="Number of data packets to capture (default: 10)")
    parser.add_argument("--channel", type=int, default=None,
                        help="Channel to display waveform for (default: all active)")
    parser.add_argument("--no-replug", action="store_true",
                        help="Use the device as left by ATK instead of waiting for a replug")
    args = parser.parse_args()

    # --- Step 1: Init via ATK ---
    print("[ Step 1: Init via ATK-Logic ]")
    proc = launch_atk()
    if not proc:
        print("ERROR: ATK-Logic failed to connect device."); sys.exit(1)
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait()
    print("  ATK killed.\n")
    time.sleep(0.3)

    # --- Step 2: Boot (replug for fresh device state) ---
    # ATK always starts from a freshly-plugged device — CMD_START then returns
    # a capability echo, which is required for Phase 7 to arm the data stream.
    # Without replug the device has stale capture data and CMD_START returns
    # a channel ACK instead, so Phase 7 never fires.
    if args.no_replug:
        print("[ Step 2: Using device as left by ATK (no replug) ]")
        try:
            dev = boot.get_connected_device()
        except RuntimeError as e:
            print(f"ERROR: {e}"); sys.exit(1)
    else:
        print("[ Step 2: Replug device for clean state ]")
        print("  Unplug and replug the analyzer now...")
        try:
            dev = boot.wait_for_device()
        except RuntimeError as e:
            print(f"ERROR: {e}"); sys.exit(1)

    # gentle=True: OS already enumerated the device after replug,
    # skip set_configuration/clear_halt which reset endpoints and break reads.
    dev = boot.open_device(dev, gentle=True)

    try:
        result = boot.boot(dev, keep_reader=True)
    except RuntimeError as e:
        print(f"ERROR: Boot failed: {e}"); sys.exit(1)

    if not result.get("armed"):
        print("ERROR: Capture not armed (Phase 7 failed)."); sys.exit(1)

    reader = result["reader"]

    print(f"\n[ Step 3: Capturing {args.packets} data packet(s) ]")

    captured = []
    seen = 0
    deadline = time.monotonic() + 10
    while len(captured) < args.packets and time.monotonic() < deadline:
        data, status = reader.read_one(timeout_s=0.5)
        if status == "data":
            seen += 1
            hdr = data[:4].hex() if data else "----"
            if seen <= 5:
                print(f"  [PKT] {len(data):6}B  hdr={hdr}  data={is_data_packet(data)}")
            if is_data_packet(data):
                captured.append(data)
                sys.stdout.write(f"\r  Got {len(captured)}/{args.packets} packets")
                sys.stdout.flush()

    if seen == 0:
        print("  (no packets received at all)")
    reader.request_stop()
    print(f"\n  Captured {len(captured)} packet(s), "
          f"{len(captured) * SAMPLES_PER_PKT} samples total\n")

    if not captured:
        print("No data packets received."); sys.exit(1)

    # --- Step 4: Decode ---
    all_samples = []
    for pkt in captured:
        all_samples.extend(decode_packet(pkt))

    print("[ Step 4: Channel activity ]")
    active = []
    for ch in range(N_CHANNELS):
        bits = [channel_bit(s, ch) for s in all_samples]
        highs = sum(bits)
        lows  = len(bits) - highs
        if highs > 0 and lows > 0:
            active.append(ch)
            print(f"  CH{ch+1:02d}  transitions detected  "
                  f"(high={highs}, low={lows})")
        elif highs == len(bits):
            print(f"  CH{ch+1:02d}  constant HIGH")
        else:
            print(f"  CH{ch+1:02d}  constant LOW")

    # --- Step 5: Waveform ---
    channels_to_show = [args.channel - 1] if args.channel else (active or [0])
    print(f"\n[ Step 5: Waveform (▄ = HIGH) ]")
    for ch in channels_to_show:
        label = f"CH{ch+1:02d}"
        wave  = waveform_summary(all_samples, ch)
        print(f"  {label}  |{wave}|")

    # --- Save raw ---
    out = "capture_live.bin"
    with open(out, "wb") as f:
        for pkt in captured:
            f.write(pkt)
    print(f"\n  Raw packets saved to {out}")


if __name__ == "__main__":
    main()
