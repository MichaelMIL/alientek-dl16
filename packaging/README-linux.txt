ATK DL16 Plus tools — Linux bundle (x86_64)
============================================

No Python needed: everything is in this folder. Needs the system's libusb (installed on
practically every distribution; else: sudo apt install libusb-1.0-0).

1. Let normal users open the analyzer (once):

     echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="ffcc", MODE="0666"' \
       | sudo tee /etc/udev/rules.d/99-atk-logic-analyzer.rules
     sudo udevadm control --reload-rules && sudo udevadm trigger

2. Start the web viewer:          ./atk web --open        → http://127.0.0.1:8080
   Command-line recorder:         ./atk record --help
   MCP server for Claude Code:    claude mcp add atk-logic -- "$PWD/atk" mcp

Recordings, exports and your own protocol decoders (decoders/) live in this folder.
Protocol library: install libsigrokdecode (e.g. sudo apt install libsigrokdecode4, or PulseView)
and/or ATK-Logic for the 200+ decoders. Docs: docs/ (start with README.md).
