"""
atk.paths — where the tools keep their files (recordings, exports, custom decoders, docs).

- source checkout: the repository root;
- release bundle (PyInstaller): the folder of the `atk` executable — recordings, exports and your
  decoders (decoders/) sit next to it and stay writable;
- installed with pip: a per-user folder (~/.local/share/atk-dl16, %APPDATA%\\atk-dl16,
  ~/Library/Application Support/atk-dl16).

$ATK_HOME overrides all of them.
"""
import os
import sys

FROZEN = bool(getattr(sys, "frozen", False))
_PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _user_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "atk-dl16")


if os.environ.get("ATK_HOME"):
    ROOT = os.environ["ATK_HOME"]
elif FROZEN:
    ROOT = os.path.dirname(os.path.abspath(sys.executable))
elif os.path.isfile(os.path.join(_PKG_PARENT, "pyproject.toml")):     # a checkout (also pip install -e)
    ROOT = _PKG_PARENT
else:                                                                 # pip install into site-packages
    ROOT = _user_dir()


def utf8_console():
    """Print UTF-8 whatever the console (Windows pipes and consoles default to cp1252, which can't
    show "→", "µs" …); characters a console can't show become "?" instead of a crash."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):        # replaced / detached streams
            pass
