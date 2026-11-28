"""
Export all fields from a .pcapng file to JSON using tshark.
Usage: python pcap_to_json.py capture.pcapng [output.json]
"""

import subprocess
import sys
import json
from pathlib import Path


def export(pcap_path: str, out_path: str):
    cmd = ['tshark', '-r', pcap_path, '-T', 'json']

    print(f"Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        print(f"tshark error:\n{result.stderr}")
        sys.exit(1)

    data = json.loads(result.stdout)

    # Flatten _source.layers into a simple list of dicts
    frames = []
    for entry in data:
        layers = entry.get('_source', {}).get('layers', {})
        frame = {}
        for key, val in layers.items():
            frame[key] = val[0] if isinstance(val, list) and len(val) == 1 else val
        frames.append(frame)

    with open(out_path, 'w') as f:
        json.dump(frames, f, indent=2)

    print(f"Exported {len(frames)} frames -> {out_path}")


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('Usage: python pcap_to_json.py capture.pcapng [output.json]')
        sys.exit(1)

    pcap = sys.argv[1]
    out  = sys.argv[2] if len(sys.argv) > 2 else Path(pcap).stem + '_usb.json'
    export(pcap, out)
