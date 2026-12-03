"""
atk — Python library for the ALIENTEK ATK DL16 Plus logic analyzer.

    from atk.driver import ATK          # USB driver: init / boot / capture
    from atk import analysis as A       # edge lists, decoders, exporters
    from atk import recordings          # on-disk recording format

    python3 -m atk.record --uart 2:115200      # headless recorder CLI

The web viewer (webapp/) and the MCP server (mcp_server/) are separate packages
built on this library.
"""
__version__ = "1.2.0"
