# `mcp_server/` — MCP server for AI assistants

Lets Claude Code, Claude Desktop or any MCP client control the analyzer: capture,
configure the acquisition (1 MHz – 1 GHz, channels), set a hardware trigger, drive the
PWM outputs, measure, decode, monitor a UART, export, manage recordings, run a PWM loop-back self-test, detect unknown protocols (32 tools).

It talks to the [web viewer](../webapp) backend over HTTP — starting it automatically if
needed — so every capture also appears live in the browser.

```bash
python3 -m mcp_server                 # stdio transport, from the repository root
python3 mcp_server/server.py          # same, by path (works from any directory)
claude mcp add atk-logic -- "$PWD/myenv/bin/python3" "$PWD/mcp_server/server.py"
```

The repository's [`.mcp.json`](../.mcp.json) registers it with Claude Code automatically.
Tools, setup and live test results: [docs/mcp-server.md](../docs/mcp-server.md).
