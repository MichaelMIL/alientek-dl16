"""
test_boot.py — End-to-end boot sequence test for ATK Logic Analyzer

Workflow:
  1. Launch ATK-Logic (via LD_LIBRARY_PATH) to initialize device FPGA
  2. Wait until ATK reports device connected (watches stdout for the log line)
  3. SIGKILL ATK — preserves FPGA state (graceful exit resets it)
  4. Run boot sequence via boot.py APIs
  5. Assert each phase passed and print a summary
"""

import os
import sys
import signal
import subprocess
import time
import usb.core
import usb.backend.libusb1

# Add project root to path so we can import boot.py
sys.path.insert(0, os.path.dirname(__file__))
import boot

ATK_BIN  = "/opt/apps/atk-logic/ATK-Logic"
ATK_LIBS = "/opt/apps/atk-logic/lib"
CONNECT_MARKER = "设备连接成功"   # "device connected successfully"
ATK_WAIT_TIMEOUT = 30            # seconds to wait for ATK to connect device

PASS = "\033[32mPASS\033[0m"
FAIL = "\033[31mFAIL\033[0m"
SKIP = "\033[33mSKIP\033[0m"

results = []

def check(name, ok, detail=""):
    status = PASS if ok else FAIL
    msg = f"  [{status}] {name}"
    if detail:
        msg += f"  ({detail})"
    print(msg)
    results.append((name, ok))
    return ok


def launch_atk():
    """Start ATK-Logic and wait until it reports device connected."""
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = ATK_LIBS

    print("[ Step 1: Launch ATK-Logic ]")
    proc = subprocess.Popen(
        [ATK_BIN],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        text=True,
        bufsize=1,
    )

    deadline = time.monotonic() + ATK_WAIT_TIMEOUT
    connected = False
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                print(f"  ATK-Logic exited early (code {proc.returncode})")
                break
            continue
        line = line.rstrip()
        if CONNECT_MARKER in line:
            print(f"  ATK: {line}")
            connected = True
            break

    if not connected:
        proc.kill()
        proc.wait()
        return None, False

    return proc, True


def kill_atk(proc):
    """SIGKILL ATK — prevents libusb cleanup that would reset device state."""
    print("\n[ Step 2: SIGKILL ATK-Logic ]")
    try:
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=2)
        print(f"  Killed PID {proc.pid}")
    except ProcessLookupError:
        print(f"  PID {proc.pid} already gone")
    except Exception as e:
        print(f"  Kill error: {e}")


def find_device():
    backend = usb.backend.libusb1.get_backend()
    return usb.core.find(
        idVendor=boot.VENDOR_ID,
        idProduct=boot.PRODUCT_ID,
        backend=backend,
    )


def run_boot_test(dev):
    """Run the boot sequence and return the result dict."""
    print("\n[ Step 3: Boot sequence ]")
    dev = boot.open_device(dev, gentle=True)
    return boot.boot(dev), dev


def main():
    print("=" * 60)
    print("  ATK Logic Analyzer — Boot Sequence Test")
    print("=" * 60 + "\n")

    # --- Step 1: ATK init ---
    proc, atk_ok = launch_atk()
    if not check("ATK-Logic connected device", atk_ok):
        print("\nAborting — ATK-Logic failed to connect device.")
        sys.exit(1)

    # --- Step 2: Kill ATK ---
    kill_atk(proc)
    time.sleep(0.1)  # brief pause to let kernel release interface

    # --- Step 3: Find device ---
    dev = find_device()
    if not check("Device found after ATK kill", dev is not None,
                 f"bus={dev.bus} addr={dev.address}" if dev else ""):
        print("\nAborting — device not found.")
        sys.exit(1)

    # --- Step 4: Boot ---
    t0 = time.monotonic()
    try:
        result, dev = run_boot_test(dev)
    except RuntimeError as e:
        check("Boot sequence completed", False, str(e))
        print("\nAborting — boot failed.")
        sys.exit(1)
    finally:
        try:
            usb.util.release_interface(dev, 0)
            usb.util.dispose_resources(dev)
        except Exception:
            pass
    elapsed = time.monotonic() - t0

    # --- Assertions ---
    print("\n[ Step 4: Assertions ]")
    identity = result.get("identity", {})
    cap      = result.get("capability", {})

    check("Identity received",
          bool(identity),
          f"revision={identity.get('revision')} FW={identity.get('fw_major')}.{identity.get('fw_minor')}" if identity else "")

    check("Firmware revision is 'a'",
          identity.get("revision") == "a")

    check("Firmware version 9.2",
          identity.get("fw_major") == 9 and identity.get("fw_minor") == 2)

    check("Capability received",
          bool(cap),
          f"item_count={cap.get('item_count')}" if cap else "")

    check("Capability status accepted (0x02)",
          cap.get("status") == 2)

    check("Capability item count == 54",
          cap.get("item_count") == 54)

    check("Channel config responses == 2",
          result.get("ch_responses", 0) == 2)

    check("CMD_START accepted",
          result.get("accepted") is True)

    # --- Summary ---
    passed = sum(1 for _, ok in results if ok)
    total  = len(results)
    print(f"\n{'=' * 60}")
    print(f"  Result  : {passed}/{total} checks passed  ({elapsed:.2f}s)")
    print(f"  Overall : {PASS if passed == total else FAIL}")
    print("=" * 60)

    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
