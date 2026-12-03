"""
atk.record — headless continuous recording (no browser needed).

Captures back-to-back (or one capture every --interval seconds), saves every capture to
data/recordings/<timestamp>/ (same format the web app loads via "Recordings"), and optionally
prints decoded UART text live.

  python3 -m atk.record                          # record until Ctrl+C
  python3 -m atk.record --captures 100           # stop after 100 captures
  python3 -m atk.record --minutes 10 --uart 2:115200
  python3 -m atk.record --interval 60            # one 500 ms capture per minute
  python3 -m atk.record --activity-only --no-save --uart 2:115200   # live serial monitor

Stop the web viewer (python3 -m webapp) first — only one process can own the analyzer.
"""
import argparse, json, os, signal, sys, time
from datetime import datetime

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:                      # allow `python3 atk/<module>.py` as well as `-m`
    _sys.path.insert(0, _ROOT)

from atk import driver as D
from atk import analysis as A
from atk.recordings import Cap, save_capture, REC_DIR


def wait_until(t: float, stop: dict, clock=time.monotonic, sleep=time.sleep, step: float = 0.2) -> bool:
    """Sleep until clock() >= t in short steps; False if stop["flag"] was set meanwhile."""
    while not stop["flag"]:
        left = t - clock()
        if left <= 0:
            return True
        sleep(min(step, left))
    return False


def main():
    from atk.paths import utf8_console
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--captures", type=int, default=0, help="stop after N captures (0 = unlimited)")
    ap.add_argument("--minutes", type=float, default=0, help="stop after N minutes")
    ap.add_argument("--uart", action="append", default=[], metavar="CH:BAUD",
                    help="decode UART on channel CH (1-16) and print it, e.g. 2:115200 (repeatable)")
    ap.add_argument("--activity-only", action="store_true", help="only keep captures with edges")
    ap.add_argument("--no-save", action="store_true", help="don't write captures to disk")
    ap.add_argument("--rearm", choices=["fast", "full"], default="fast")
    ap.add_argument("--interval", type=float, default=0, metavar="SECONDS",
                    help="start a capture every SECONDS (from the start of the previous one; "
                         "0 = back-to-back, longer captures are followed immediately)")
    args = ap.parse_args()
    if not 0 <= args.interval <= 86400:
        ap.error("--interval must be 0 … 86400 s")

    uarts = []
    for u in args.uart:
        ch, baud = u.split(":")
        uarts.append((int(ch) - 1, int(baud)))

    out = None
    if not args.no_save:
        out = os.path.join(REC_DIR, datetime.now().strftime("%Y%m%d-%H%M%S"))
        os.makedirs(out, exist_ok=True)
        json.dump({"started": time.time(), "rate": D.SAMPLE_RATE, "depth": D.DEPTH,
                   "names": [f"CH{c + 1:02d}" for c in range(D.NCH)], "tool": "atk.record"},
                  open(os.path.join(out, "session.json"), "w"))
        print(f"recording to {out}", file=sys.stderr)

    stop = {"flag": False}
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))
    t_end = time.time() + args.minutes * 60 if args.minutes else None
    n = saved = skipped = 0
    line = {u: "" for u in uarts}
    last_end = None
    next_start = 0.0                            # time.monotonic() of the next capture

    with D.ATK(verbose=False, rearm=args.rearm) as dev:
        dev.init()
        print("analyzer ready — Ctrl+C to stop", file=sys.stderr)
        t0 = time.time()
        while not stop["flag"]:
            if args.captures and n >= args.captures:
                break
            if t_end and time.time() >= t_end:
                break
            if args.interval:
                deadline = next_start if not t_end else min(next_start, time.monotonic() + t_end - time.time())
                if not wait_until(deadline, stop) or (t_end and time.time() >= t_end):
                    break
                next_start = time.monotonic() + args.interval     # counted from this capture's start
            try:
                c = dev.capture()
            except D.ATKError as e:
                print(f"[capture failed: {e}]", file=sys.stderr)
                continue
            n += 1
            sigs = A.signals_from_packed(c.packed)
            gap = None if last_end is None else (c.t_start - last_end) * 1e3
            last_end = c.t_start + sigs[0].n / D.SAMPLE_RATE
            if args.activity_only and not any(s.nedges for s in sigs):
                skipped += 1
                continue
            if out:
                save_capture(out, Cap(n, c.t_start, sigs, n, gap))
                saved += 1
            for (ch, baud) in uarts:
                for a in A.decode_uart(sigs[ch], D.SAMPLE_RATE, baud):
                    v = a["val"]
                    if v == 10:
                        ts = datetime.fromtimestamp(c.t_start + a["s"] / D.SAMPLE_RATE).strftime("%H:%M:%S.%f")[:-3]
                        pre = f"CH{ch + 1:02d} " if len(uarts) > 1 else ""
                        print(f"{ts}  {pre}{line[(ch, baud)]}", flush=True)
                        line[(ch, baud)] = ""
                    elif v != 13:
                        line[(ch, baud)] += chr(v) if 32 <= v < 127 else f"<{v:02X}>"
            if not uarts:
                act = [f"CH{i + 1:02d}:{s.nedges}" for i, s in enumerate(sigs) if s.nedges]
                print(f"#{n} {datetime.fromtimestamp(c.t_start):%H:%M:%S} "
                      f"{'gap %.0f ms ' % gap if gap is not None else ''}{' '.join(act) or 'idle'}", flush=True)

    el = time.time() - t0
    print(f"\n{n} captures in {el:.1f}s ({n * 0.5 / el * 100:.0f}% coverage), "
          f"{saved} saved, {skipped} skipped" + (f" → {out}" if out else ""), file=sys.stderr)


if __name__ == "__main__":
    main()
