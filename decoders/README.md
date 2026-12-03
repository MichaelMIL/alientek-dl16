# Custom protocol decoders

Your own protocol decoders (libsigrokdecode format) go here, one folder each. They appear in the
web app's protocol library under **Custom** (click **Reload** after changes), in the MCP server's
`list_sigrok_decoders(kind="custom")` and in `atk.sigrok`. This folder is searched first, so a
decoder here can also replace an installed one with the same id. `$ATK_DECODERS` points to
another folder instead.

| Folder | Kind | |
|---|---|---|
| [pulse_width](pulse_width/pd.py) | base: one channel | width of every high/low pulse, period, frequency, duty cycle |
| [text_lines](text_lines/pd.py) | upper layer on UART | joins received bytes into text lines |

How to write one: [docs/custom-decoders.md](../docs/custom-decoders.md).
