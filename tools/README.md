# `tools/` — capture-analysis helpers

| File | Purpose |
|------|---------|
| `pcap_to_json.py` | Export a Wireshark capture to JSON (`tshark -T json`) |
| `pcap_fields.py` | Export all USB fields tab-separated |
| `pcap_dump.py` | Full hex dump of a capture |
| `start_usb_monitor.sh` | Load `usbmon` and start a `tshark` capture |
| `usblog/atk_usblog.c` | `LD_PRELOAD` shim that logs every bulk OUT transfer of an app (e.g. ATK-Logic) — **no root, no usbmon**. Build: `gcc -shared -fPIC -O2 -o atk_usblog.so atk_usblog.c -ldl`; run: `ATK_USBLOG=out.log LD_PRELOAD=$PWD/atk_usblog.so /opt/apps/atk-logic/ATK-Logic.sh`; decode 2048-byte lines with `atk.protocol.parse_fpga_command()` |

Filter traces to the analyzer before sharing them:
`tshark -r raw.pcapng -Y 'usb.device_address==14' -w out.analyzer.pcapng`.
Image-generation tools for the docs live in [`docs/tools/`](../docs/tools).
