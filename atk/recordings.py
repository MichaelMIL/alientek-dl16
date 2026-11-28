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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # repository root
REC_DIR = os.environ.get("ATK_RECORDINGS", os.path.join(ROOT, "data", "recordings"))
RATE = SAMPLE_RATE
DEFAULT_NAMES = [f"CH{c + 1:02d}" for c in range(NCH)]


class Cap:
    __slots__ = ("id", "t", "signals", "seq", "gap_ms", "session")

    def __init__(self, id, t, signals, seq, gap_ms=None, session=None):
        self.id, self.t, self.signals, self.seq = id, t, signals, seq
        self.gap_ms, self.session = gap_ms, session

    def meta(self) -> dict:
        return {"id": self.id, "t": self.t, "seq": self.seq, "n": self.signals[0].n,
                "dur": self.signals[0].n / RATE, "gap_ms": self.gap_ms,
                "edges": [s.nedges for s in self.signals],
                "l0": [s.l0 for s in self.signals],
                "high": [round(s.high_fraction(), 4) if s.nedges else s.l0 for s in self.signals],
                "session": self.session}


def save_capture(dirpath: str, cap: Cap):
    arrs = {f"e{c}": s.e for c, s in enumerate(cap.signals)}
    np.savez_compressed(os.path.join(dirpath, f"cap_{cap.seq:06d}.npz"),
                        l0=np.array([s.l0 for s in cap.signals], np.uint8),
                        n=np.array([s.n for s in cap.signals], np.int64),
                        t=np.array([cap.t]), **arrs)


def load_capture_file(path: str):
    z = np.load(path)
    sigs = [A.Signal(int(z["l0"][c]), z[f"e{c}"], int(z["n"][c])) for c in range(len(z["l0"]))]
    return float(z["t"][0]), sigs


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
