"""Emit a DSP56300 word map for verified Metanoia packages."""
import argparse
import hashlib
from pathlib import Path
import sys

PACKAGES = {
    "26a4510894400f20fff663b8d485123d597e0d1c97813ee7174b7aacd2cf8f41",
    "9062bd473093150c26e21d43d191cdc26003221a6530fda19335d5059348f15b",
    # DrayTek Vigor2750 v1.5.4.2 firmware_package.b
    "cff18eeea2ae613f163d0f376ab5ec9b3376ba016f1977be26898c6de375159e",
}


def decode(package, role):
    if hashlib.sha256(package).hexdigest() not in PACKAGES:
        raise ValueError("Unrecognised firmware package")

    def word(i):
        return int.from_bytes(package[i:i+3], "big")

    slot = {"ot": 0x27, "rt": 0x2a}[role]
    pos, end = word(slot), word(slot+3)
    if pos == end:
        raise ValueError("Empty firmware slot")
    key = 0x123fed
    memory = {}
    while pos < end-6:
        base, count = word(pos), word(pos+3)
        pos += 6
        if not count or pos + count*3 > end-6:
            raise ValueError("Invalid record")
        for address in range(base, base+count):
            if address in memory:
                raise ValueError("Overlapping records")
            memory[address] = (word(pos) - key) & 0xffffff
            key = ((key << 1) & 0xffffff) | (key >> 23)
            pos += 3
    if pos != end-6:
        raise ValueError("Invalid trailer offset")
    return memory


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("role", choices=("ot", "rt"))
    args = parser.parse_args()
    data = decode(args.package.read_bytes(), args.role)
    calls = [data.get(a+1) for a, v in data.items() if a < 0x400000 and v == 0x0bf080]
    hits = sum(t in data and t < 0x400000 for t in calls)
    print(f"Reset {data[0]:06x} {data[1]:06x}, mapped JSR targets {hits}/{len(calls)}",
          file=sys.stderr)
    for addr, value in sorted(data.items()):
        print(f"{addr:06x} {value:06x}")
