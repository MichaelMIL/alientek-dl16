ATK DL16 Plus tools — macOS bundle (Apple silicon)
===================================================

No Python and no Homebrew needed: libusb is included. NOT TESTED on real hardware under macOS
yet — please report what works (docs/other-platforms.md).

1. The bundle isn't signed: after unpacking, allow it once with
     xattr -dr com.apple.quarantine atk-dl16-*-macos-arm64

2. Start the web viewer:          ./atk web --open        → http://127.0.0.1:8080
   Command-line recorder:         ./atk record --help
   MCP server for Claude Code:    claude mcp add atk-logic -- "$PWD/atk" mcp

Recordings, exports and your own protocol decoders (decoders/) live in this folder.
Protocol library: brew install libsigrokdecode, or PulseView.app (both found automatically).
Docs: docs/ (start with README.md).
