ATK DL16 Plus tools — Windows bundle (x64)
==========================================

No Python needed: everything is in this folder. NOT TESTED on real hardware under Windows yet —
please report what works (docs\other-platforms.md).

1. USB driver (once): libusb needs the WinUSB driver bound to the analyzer. With Zadig
   (https://zadig.akeo.ie/): Options > List All Devices > "ATK-Logic-Analyzer" (USB ID 1A86 FFCC)
   > WinUSB > Replace Driver. If ATK-Logic stops finding the analyzer afterwards, switch the
   driver back in Device Manager.

2. Start the web viewer:          atk.exe web --open      → http://127.0.0.1:8080
   Command-line recorder:         atk.exe record --help
   MCP server for Claude Code:    claude mcp add atk-logic -- "%CD%\atk.exe" mcp

Recordings, exports and your own protocol decoders (decoders\) live in this folder.
Protocol library: install PulseView (its decoders are found automatically); for ATK-Logic's
extra decoders set ATK_LOGIC_DIR to its install folder. Docs: docs\ (start with README.md).
