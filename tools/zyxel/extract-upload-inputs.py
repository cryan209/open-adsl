#!/usr/bin/env python3
"""Extract the three known replay inputs from a local Zyxel ABQ.11 ZIP."""
import argparse
import bz2
import hashlib
from pathlib import Path
import struct
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="local 353ABQ11C0 ZIP")
    parser.add_argument("output", type=Path, help="new directory outside Git")
    args = parser.parse_args()
    with zipfile.ZipFile(args.archive) as archive:
        image = archive.read("353ABQ11C0/353ABQ11C0.bin")
    records = (
        (0x19000, b"BCM ATU-C", 0x54BC, 0x54BC, 0x40, "bcm-atuc-small.bin",
         "b4683bdaebbcbbea1c3ee663b6386497142b9a6d41d02e5ba652be0f635183e1"),
        (0x1E800, b"BCM ATU-C", 0x71C00, 0x71C00, 0x40, "bcm-atuc-large.bin",
         "ffdb4f63b876f2a906ba594e0c93c24277b91e2815a624981537bcd6bd145c28"),
        (0x90500, b"RAS ies1248", 0x838D44, 0x28344F, 0xE0, "zyxel-ras-host-mips.bin",
         "a9ddd075e4d985b46e4bf390f5602bdcaa78520339246f5ab55c9065051da2f9"),
    )
    outputs = {}
    for offset, label, size, stored, flags, name, sha256 in records:
        header = image[offset:offset + 48]
        if (header[6:10] != b"SIG\x04" or header[24:39].rstrip(b"\0") != label
                or struct.unpack_from(">IIB", header, 10) != (size, stored, flags)):
            parser.error(f"unexpected record header at 0x{offset:x}")
        payload = image[offset + 48:offset + 48 + stored]
        if flags == 0xE0:
            payload = bz2.decompress(payload)
        if len(payload) != size or hashlib.sha256(payload).hexdigest() != sha256:
            parser.error(f"payload does not match the known image: {name}")
        outputs[name] = payload
    args.output.mkdir()
    for name, payload in outputs.items():
        (args.output / name).write_bytes(payload)
        print(f"{name}: {len(payload)} verified bytes")


if __name__ == "__main__":
    main()
