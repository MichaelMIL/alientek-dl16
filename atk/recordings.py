"""
atk.recordings — capture container and the on-disk recording format.

A recording is a folder data/recordings/<YYYYmmdd-HHMMSS>/ with session.json and one
compressed .npz per capture (edge lists, see docs/python-library.md#file-formats).
Used by the recorder CLI (atk.record), the web viewer and the docs tools.
"""
from __future__ import annotations

import glob, json, os

import numpy as np

from atk import analysis as A
from atk.driver import SAMPLE_RATE, NCH

from atk.paths import ROOT                                                    # repository root / bundle folder
REC_DIR = os.environ.get("ATK_RECORDINGS", os.path.join(ROOT, "data", "recordings"))
RATE = SAMPLE_RATE
DEFAULT_NAMES = [f"CH{c + 1:02d}" for c in range(NCH)]


def filter_signals(signals: list, glitch: dict, rate: int) -> list:
    """Apply a glitch filter {channel: pulse width in ns}; pulses up to that width are removed."""
    g = {int(c): int(ns * rate / 1e9 + 1e-6) for c, ns in glitch.items()}
    return [s.filtered(g[c]) if g.get(c) else s for c, s in enumerate(signals)]


class Cap:
    __slots__ = ("id", "t", "raw", "_view", "glitch", "seq", "gap_ms", "session", "rate", "enabled", "truncated", "trigger")

    def __init__(self, id, t, signals, seq, gap_ms=None, session=None, rate=RATE, enabled=None,
                 truncated=False):
        self.id, self.t, self.raw, self.seq = id, t, signals, seq
        self.glitch, self._view = {}, None
        self.trigger = None                      # trigger sample, if known (imported files)
        self.gap_ms, self.session, self.rate = gap_ms, session, int(rate)
        self.truncated = bool(truncated)          # RLE capture cut short by a full device memory
        self.enabled = list(range(len(signals))) if enabled is None else [int(c) for c in enabled]

    @property
    def signals(self) -> list[A.Signal]:
        """Signals after the glitch filter (`raw` = as recorded)."""
        if self._view is None:
            self._view = filter_signals(self.raw, self.glitch, self.rate)
        return self._view

    def set_glitch(self, glitch: dict):
        self.glitch, self._view = dict(glitch), None

    def meta(self) -> dict:
        return {"id": self.id, "t": self.t, "seq": self.seq, "n": self.signals[0].n,
                "rate": self.rate, "dur": self.signals[0].n / self.rate, "gap_ms": self.gap_ms,
                "edges": [s.nedges for s in self.signals],
                "l0": [s.l0 for s in self.signals],
                "high": [round(s.high_fraction(), 4) if s.nedges else s.l0 for s in self.signals],
                "session": self.session, "enabled": self.enabled,
                "truncated": self.truncated, "trigger": self.trigger}


def save_capture(dirpath: str, cap: Cap):
    arrs = {f"e{c}": s.e for c, s in enumerate(cap.raw)}
    np.savez_compressed(os.path.join(dirpath, f"cap_{cap.seq:06d}.npz"),
                        l0=np.array([s.l0 for s in cap.raw], np.uint8),
                        n=np.array([s.n for s in cap.raw], np.int64),
                        t=np.array([cap.t]), rate=np.array([cap.rate], np.int64),
                        enabled=np.array(cap.enabled, np.int8),
                        truncated=np.array([cap.truncated]), **arrs)


def load_capture_file(path: str):
    """→ (wall-clock start, 16 Signals). Use load_capture_rate() for the sample rate."""
    z = np.load(path)
    sigs = [A.Signal(int(z["l0"][c]), z[f"e{c}"], int(z["n"][c])) for c in range(len(z["l0"]))]
    return float(z["t"][0]), sigs


def load_capture_enabled(path: str) -> list[int] | None:
    """Recorded channels (None = all, for files saved before channel selection existed)."""
    z = np.load(path)
    return [int(c) for c in z["enabled"]] if "enabled" in z.files else None


def load_capture_truncated(path: str) -> bool:
    z = np.load(path)
    return bool(z["truncated"][0]) if "truncated" in z.files else False


def load_capture_rate(path: str) -> int:
    """Sample rate stored with a capture (files from before 2026-11-28 are 20 MS/s)."""
    z = np.load(path)
    return int(z["rate"][0]) if "rate" in z.files else RATE


def list_recordings() -> list[dict]:
    out = []
    for d in sorted(glob.glob(os.path.join(REC_DIR, "*")), reverse=True):
        if not os.path.isdir(d):
            continue
        files = glob.glob(os.path.join(d, "cap_*.npz"))
        size = sum(os.path.getsize(f) for f in files)
        info = {}
        try:
            info = json.load(open(os.path.join(d, "session.json")))
        except Exception:
            pass
        out.append({"name": os.path.basename(d), "captures": len(files), "bytes": size, **info})
    return out
