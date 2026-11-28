"""
Export full hex dump from a .pcapng file using tshark -x.
Usage: python pcap_dump.py capture.pcapng [output.txt]
"""

import subprocess
import sys
from pathlib import Path


def export(pcap_path: str, out_path: str):
    cmd = ["tshark", "-r", pcap_path, "-x"]

    print(f"Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        print(f"tshark error:\n{result.stderr}")
        sys.exit(1)

    with open(out_path, "w") as f:
        f.write(result.stdout)

    lines = result.stdout.count("\n")
    print(f"Exported {lines} lines -> {out_path}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python pcap_dump.py capture.pcapng [output.txt]")
        sys.exit(1)

    pcap = sys.argv[1]
    out  = sys.argv[2] if len(sys.argv) > 2 else Path(pcap).stem + "_dump.txt"
    export(pcap, out)
