import usb.core, usb.util

dev = usb.core.find(idVendor=0x1a86, idProduct=0xffcc)
dev.set_configuration()
cfg = dev.get_active_configuration()
iface = cfg[(0,0)]
for ep in iface:
    print(f"ep {ep.bEndpointAddress:#04x}  attr={ep.bmAttributes:#04x}  dir={'IN' if ep.bEndpointAddress & 0x80 else 'OUT'}  maxPkt={ep.wMaxPacketSize}")