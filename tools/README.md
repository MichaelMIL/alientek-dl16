# `tools/` — capture-analysis helpers

| File | Purpose |
|------|---------|
| `pcap_to_json.py` | Export a Wireshark capture to JSON (`tshark -T json`) |
| `pcap_fields.py` | Export all USB fields tab-separated |
| `pcap_dump.py` | Full hex dump of a capture |
| `start_usb_monitor.sh` | Load `usbmon` and start a `tshark` capture |

Filter traces to the analyzer before sharing them:
`tshark -r raw.pcapng -Y 'usb.device_address==14' -w out.analyzer.pcapng`.
Image-generation tools for the docs live in [`docs/tools/`](../docs/tools).
