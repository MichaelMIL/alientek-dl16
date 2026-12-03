"""
atk — one command for the release bundles (and `pip install`):

    atk web [--open] [--port 8080] …     the web viewer        (= python3 -m webapp)
    atk mcp                              the MCP server, stdio  (= python3 -m mcp_server)
    atk record …                         command-line recorder (= python3 -m atk.record)
    atk --version
"""
import sys

COMMANDS = {"web": ("webapp.server", "the web viewer"),
            "mcp": ("mcp_server.server", "the MCP server for AI assistants (stdio)"),
            "record": ("atk.record", "the command-line recorder")}


def main():
    import multiprocessing
    multiprocessing.freeze_support()            # decode worker processes in the release bundle
    from atk.paths import utf8_console
    utf8_console()
    args = sys.argv[1:]
    if args[:1] in (["--version"], ["-V"]):
        try:
            from importlib.metadata import version
            print("atk-dl16", version("atk-dl16"))
        except Exception:                       # noqa: BLE001 — bundle without metadata
            from atk import __version__
            print("atk-dl16", __version__)
        return
    if not args or args[0] not in COMMANDS:
        print(__doc__.strip())
        for k, (_, what) in COMMANDS.items():
            print(f"  {k:8s} {what}")
        sys.exit(0 if args[:1] in (["-h"], ["--help"]) else 2)
    import importlib
    mod = importlib.import_module(COMMANDS[args[0]][0])
    sys.argv = [f"atk {args[0]}"] + args[1:]
    mod.main()


if __name__ == "__main__":
    main()
