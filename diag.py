"""
Raw libusb diagnostic — bypasses pyusb entirely.
Uses ctypes directly to rule out pyusb backend issues.

Run with: sudo python diag.py
"""
import usb.core
import usb.util
import usb.backend.libusb1
import time
import sys
import subprocess

VENDOR_ID  = 0x1a86
PRODUCT_ID = 0xffcc
EP_OUT     = 0x02
EP_IN      = 0x81


# ---------------------------------------------------------------------------
# Hotplug — wait for device to appear
# ---------------------------------------------------------------------------

def wait_for_device(poll_interval: float = 0.05) -> usb.core.Device:
    """
    Poll for the device every poll_interval seconds.
    Returns immediately once found — fast polling so we claim it
    before the ATK app does.
    """
    backend = usb.backend.libusb1.get_backend()
    if backend is None:
        raise RuntimeError("libusb1 not found. Install libusb-1.0.")

    print(f"Waiting for device {VENDOR_ID:#06x}:{PRODUCT_ID:#06x} "
          f"to be connected... (plug it in now)")

    # Record devices already present so we detect a NEW connection
    already = set()
    existing = usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID,
                              find_all=True, backend=backend)
    for d in (existing or []):
        already.add((d.bus, d.address))

    if already:
        print(f"  (device already connected at {already} — unplug and replug to trigger)")

    spinner = ['|', '/', '-', '\\']
    spin_i  = 0
    while True:
        time.sleep(poll_interval)
        found = usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID,
                              find_all=True, backend=backend)
        for dev in (found or []):
            key = (dev.bus, dev.address)
            if key not in already:
                print(f"\n  Device appeared: bus={dev.bus} device={dev.address}")
                return dev

        # Show spinner
        print(f"\r  Waiting {spinner[spin_i % 4]}", end='', flush=True)
        spin_i += 1

wait_for_device()
# ---------------------------------------------------------------------------
# 1. Check what the kernel thinks owns the device right now
# ---------------------------------------------------------------------------
print("=== 1. Kernel USB device state ===")
result = subprocess.run(['lsusb', '-d', f'{VENDOR_ID:04x}:{PRODUCT_ID:04x}', '-v'],
                        capture_output=True, text=True)
for line in result.stdout.splitlines():
    if any(k in line for k in ['idVendor','idProduct','bNumEndpoints',
                                'bEndpointAddress','bmAttributes','wMaxPacket',
                                'bConfigurationValue','iInterface','bInterfaceClass']):
        print(f"  {line.strip()}")

print()
result2 = subprocess.run(['lsusb', '-t'], capture_output=True, text=True)
for line in result2.stdout.splitlines():
    if '1a86' in line.lower() or 'atk' in line.lower() or 'ffcc' in line.lower():
        print(f"  tree: {line.strip()}")

# ---------------------------------------------------------------------------
# 2. Check /dev/bus/usb permissions and driver binding
# ---------------------------------------------------------------------------
print("\n=== 2. /sys driver binding ===")
import os, glob
for path in glob.glob('/sys/bus/usb/devices/*/idVendor'):
    try:
        if open(path).read().strip() == f'{VENDOR_ID:04x}':
            dev_dir = os.path.dirname(path)
            prod = open(os.path.join(dev_dir, 'idProduct')).read().strip()
            if prod == f'{PRODUCT_ID:04x}':
                print(f"  Device dir: {dev_dir}")
                driver = os.path.join(dev_dir, 'driver')
                if os.path.islink(driver):
                    print(f"  Device driver: {os.readlink(driver)}")
                else:
                    print(f"  Device driver: (none)")
                # Check interfaces
                for idir in glob.glob(os.path.join(dev_dir, dev_dir.split('/')[-1]+':*')):
                    idriver = os.path.join(idir, 'driver')
                    if os.path.islink(idriver):
                        print(f"  Interface {os.path.basename(idir)} driver: {os.readlink(idriver)}")
                    else:
                        print(f"  Interface {os.path.basename(idir)} driver: (none)")
    except:
        pass

# ---------------------------------------------------------------------------
# 3. Try reading using a direct open() on /dev/bus/usb (raw USB device file)
# ---------------------------------------------------------------------------
print("\n=== 3. Find USB device file ===")
usb_dev_path = None
for bus_dir in glob.glob('/dev/bus/usb/00*/'):
    for dev_file in glob.glob(bus_dir + '*'):
        try:
            import struct
            with open(dev_file, 'rb') as f:
                # USB descriptor starts with bLength, bDescriptorType, bcdUSB...
                data = f.read(18)
                if len(data) >= 18:
                    # Device descriptor: offset 8=idVendor, 10=idProduct (little-endian)
                    vid = struct.unpack_from('<H', data, 8)[0]
                    pid = struct.unpack_from('<H', data, 10)[0]
                    if vid == VENDOR_ID and pid == PRODUCT_ID:
                        usb_dev_path = dev_file
                        print(f"  Found at: {dev_file}")
        except:
            pass

# ---------------------------------------------------------------------------
# 4. Use pyusb but with explicit backend selection
# ---------------------------------------------------------------------------
print("\n=== 4. pyusb backend test ===")
import usb.core
import usb.backend.libusb1
import usb.backend.libusb0
import usb.backend.openusb

for backend_name, backend_mod in [
    ('libusb1', usb.backend.libusb1),
    ('libusb0', usb.backend.libusb0),
]:
    try:
        backend = backend_mod.get_backend()
        if backend is None:
            print(f"  {backend_name}: not available")
            continue
        dev = usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID, backend=backend)
        if dev is None:
            print(f"  {backend_name}: device not found")
            continue
        print(f"  {backend_name}: found bus={dev.bus} device={dev.address}")

        # Detach, claim, test write+read with this specific backend
        for iface in range(4):
            try:
                if dev.is_kernel_driver_active(iface):
                    dev.detach_kernel_driver(iface)
            except:
                pass

        usb.util.claim_interface(dev, 0)
        time.sleep(0.5)

        # Write CMD_INIT
        cmd = bytes([0x0a, 0x81, 0x0b, 0x00] + [0]*506)
        written = dev.write(EP_OUT, cmd, timeout=3000)
        print(f"    write: {written}B OK")

        # Immediately read
        got = 0
        for attempt in range(30):
            try:
                data = bytes(dev.read(EP_IN, 512, timeout=300))
                print(f"    read attempt {attempt}: GOT {len(data)}B  first8={data[:8].hex()}")
                got += 1
            except usb.core.USBTimeoutError:
                print(f"    read attempt {attempt}: timeout")
            except usb.core.USBError as e:
                print(f"    read attempt {attempt}: {e}")

        if got == 0:
            print(f"    *** {backend_name}: NO DATA received ***")

        usb.util.release_interface(dev, 0)
        usb.util.dispose_resources(dev)
        break

    except Exception as e:
        print(f"  {backend_name}: exception: {e}")

# ---------------------------------------------------------------------------
# 5. Check if usbmon is capturing (another process reading our data)
# ---------------------------------------------------------------------------
print("\n=== 5. Check for usbmon / wireshark capturing (steals our reads) ===")
result3 = subprocess.run(['lsmod'], capture_output=True, text=True)
for line in result3.stdout.splitlines():
    if 'usbmon' in line:
        print(f"  usbmon loaded: {line.strip()}")
        print("  *** Wireshark/tcpdump may be capturing and consuming device data ***")
        print("  *** Close Wireshark and try again ***")
        break
else:
    print("  usbmon: not loaded (Wireshark not capturing)")

result4 = subprocess.run(['ps', 'aux'], capture_output=True, text=True)
for proc in ['wireshark', 'tshark', 'dumpcap', 'tcpdump']:
    for line in result4.stdout.splitlines():
        if proc in line and 'grep' not in line:
            print(f"  WARNING: {proc} is running: {line.split()[:3]}")