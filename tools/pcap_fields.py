"""
Export all USB fields from a .pcapng file to a tab-separated text file.
Usage: python pcap_fields.py capture.pcapng [output.txt]
"""

import subprocess
import sys
from pathlib import Path


def get_usb_fields() -> list[str]:
    result = subprocess.run(['tshark', '-G', 'fields'], capture_output=True, text=True)
    fields = []
    seen = set()
    for line in result.stdout.splitlines():
        parts = line.split('\t')
        if len(parts) >= 3 and parts[0] == 'F' and parts[2].startswith('usb.'):
            name = parts[2]
            if name not in seen:
                seen.add(name)
                fields.append(name)
    return fields


def export(pcap_path: str, out_path: str):
    print("Discovering USB fields...")
    fields = get_usb_fields()
    print(f"  Found {len(fields)} USB fields.")

    cmd = ['tshark', '-r', pcap_path, '-T', 'fields']
    for f in fields:
        cmd += ['-e', f]

    print(f"Exporting...")
    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        print(f"tshark error:\n{result.stderr}")
        sys.exit(1)

    with open(out_path, 'w') as f:
        f.write('\t'.join(fields) + '\n')
        f.write(result.stdout)

    lines = result.stdout.count('\n')
    print(f"Exported {lines} frames -> {out_path}")


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('Usage: python pcap_fields.py capture.pcapng [output.txt]')
        sys.exit(1)

    pcap = sys.argv[1]
    out  = sys.argv[2] if len(sys.argv) > 2 else Path(pcap).stem + '_fields.txt'
    export(pcap, out)
