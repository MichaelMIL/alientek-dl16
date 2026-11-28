# `data/` — captures and sample data

| Path | Contents |
|------|----------|
| `recordings/` | Saved sessions (web viewer **Rec**, `python3 -m atk.record`, MCP `recording`). One `.npz` per capture, ~3.6 KB each |
| `recordings/20261128-175432/` | Clean reference session: 20 captures, `hello world` on CH02, recorded through the MCP tools |
| `usb_captures/` | Vendor-app USB traces, **filtered to the analyzer's traffic only** (`*.analyzer.pcapng`) |
| `samples/` | Small sample files: an exported `.sr` / `.vcd`, early raw dumps from the reverse-engineering phase |
| `raw/` | Large local-only dumps (22 MB raw streams, hex dumps) — gitignored |
| `exports/` | Files written by the MCP `export_capture` tool — gitignored |

Raw `usbmon` traces record the whole USB bus, keyboard included; only analyzer-filtered
copies belong in the repository (see `.gitignore`).
