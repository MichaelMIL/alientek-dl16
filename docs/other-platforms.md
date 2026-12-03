# Windows and macOS

**Easiest:** the release bundles on the
[releases page](https://github.com/MichaelMIL/alientek-dl16/releases/latest) — `atk-dl16-<version>-windows-x64.zip`
and `…-macos-arm64.tar.gz` need no Python (the macOS one includes libusb). Unpack, follow its
`README-<os>.txt`, run `atk web --open`. The steps below are for running from source.

Everything here was developed and tested on Linux. The code is plain Python on top of libusb
(`libusb1` package), so it should run on Windows and macOS too, but **this hasn't been tested
on real hardware** — please report what works. The steps below are the expected setup.

## What is platform-specific

| Part | Linux | Windows | macOS |
|---|---|---|---|
| USB access | udev rule (README) | WinUSB driver for the analyzer (Zadig, below) | nothing (libusb from Homebrew) |
| libusb library | system `libusb-1.0` | bundled in the `libusb1` wheel | `brew install libusb` |
| Python in the venv | `myenv/bin/python3` | `myenv\Scripts\python.exe` | `myenv/bin/python3` |
| Protocol library decoders | `/usr/share/libsigrokdecode/decoders`, `/opt/apps/atk-logic/decoders` | PulseView's folder (found by itself), ATK-Logic's via `ATK_LOGIC_DIR` | Homebrew / PulseView.app (found by itself), ATK-Logic's via `ATK_LOGIC_DIR` |
| `ir_irmp` (`tools/irmp/build_irmp.sh`) | yes | not scripted | should work (needs Xcode command line tools; `.dylib` name) |
| D1 mini test bench | `/dev/ttyUSB0` | `COM3` etc. (`mpremote connect COM3`) | `/dev/cu.usbserial-*` |

Decoder folders can always be given explicitly: `SIGROKDECODE_DIR` (one folder searched first),
`ATK_LOGIC_DIR` (ATK-Logic's install folder, its `decoders` subfolder is used), `ATK_DECODERS`
(your own decoders instead of the repo's `decoders/`).

## Windows

1. **Python 3.11+** from python.org, then in the repo folder:

   ```bat
   py -m venv myenv
   myenv\Scripts\activate
   pip install -r requirements.txt
   ```

2. **USB driver.** libusb on Windows needs the WinUSB driver bound to the analyzer
   (`1a86:ffcc`). With [Zadig](https://zadig.akeo.ie/): Options → List All Devices → pick
   *ATK-Logic-Analyzer* (USB ID `1A86 FFCC`) → WinUSB → Replace Driver.
   ATK-Logic for Windows may install its own driver for the analyzer; if it stops finding the
   analyzer afterwards, switch the driver back in Device Manager (Update driver → choose the
   previous one).

3. **Run:**

   ```bat
   python -m webapp --open
   claude mcp add atk-logic -- "%CD%\myenv\Scripts\python.exe" "%CD%\mcp_server\server.py"
   ```

   The repo's `.mcp.json` uses `myenv/bin/python3`; on Windows add the server with the command
   above instead.

4. **Protocol library:** installing PulseView (sigrok's Windows installer) puts the standard
   decoders where they are found automatically. For ATK-Logic's extra decoders set
   `ATK_LOGIC_DIR` to its install folder, e.g. `set ATK_LOGIC_DIR=C:\Program Files\ATK-Logic`.

## macOS

1. ```bash
   brew install libusb python
   python3 -m venv myenv && source myenv/bin/activate
   pip install -r requirements.txt
   ```

2. No driver or permission rule is needed for a vendor-specific USB device; if opening fails with
   `LIBUSB_ERROR_ACCESS`, check that no other program (ATK-Logic) has the analyzer open.

3. Run exactly as on Linux (`python3 -m webapp --open`, the MCP command from the README).

4. **Protocol library:** `brew install libsigrokdecode` or PulseView.app provide the standard
   decoders (both folders are searched); ATK-Logic's via `ATK_LOGIC_DIR`.

## Not portable

- `tools/usblog/` (LD_PRELOAD shims) and `tools/irmp/build_irmp.sh` are Linux tools.
- `ATK.init(allow_atk=True)`, the optional fallback that starts ATK-Logic to initialise the
  analyzer, uses the Linux install path (`/opt/apps/atk-logic`); it is never needed normally.
