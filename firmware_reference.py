"""Read version and DSL state markers from the five documented local archives."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tarfile
import zipfile
import zlib

ROOT = Path(__file__).resolve().parent / "specs" / "pdfs"


def checked(name, digest):
    path = ROOT / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"unexpected reference build: {name}")
    return path


def vigor(build, digest):
    path = checked(f"Vigor130_v3.8.5.1_{build}.zip", digest)
    with zipfile.ZipFile(path) as archive:
        name, = (n for n in archive.namelist() if n.endswith(".all"))
        image = archive.read(name)
    # Some markers are interrupted by compression. Never fill missing digits.
    versions = re.findall(rb"@\(#\)([0-9A-F](?:\.[0-9A-F]){5})(?![0-9A-F.])", image)
    return dict(image=name, tags=[x.decode() for x in versions],
                vrx_mei=b"Lantiq (VRX) DSL CPE MEI" in image)


def fritz_component():
    path = checked("FRITZ.Box_Fon_WLAN_7390-06.88.image",
                   "5806e60e7e3819cbd4ff1a7cc016e2862eb2226d8f9fdf529ec0dbbecaff9c28")
    with tarfile.open(path) as archive:
        image = archive.extractfile("./var/tmp/kernel.image").read()
    for match in re.finditer(b"\x1f\x8b\x08", image):
        try:
            data = zlib.decompress(image[match.start():], wbits=31)
        except zlib.error:
            continue
        if b"VX180" in data and b"Ikanos" in data and b"BME Firmware" in data:
            return match.start(), data
    raise ValueError("missing VX180 BME markers")


def fritz():
    offset, data = fritz_component()
    labels = re.findall(rb"XDSL_PROTO_([A-Z0-9_]+)\x00", data)
    return dict(offset=offset, size=len(data),
                annexes=[x for x in "AB" if f"G.992.1 Annex {x}".encode() in data],
                labels=sorted({x.decode() for x in labels}))



def driver():
    path = checked("drv_dsl_cpe_api_vrx-4.17.18.6.tar.gz",
                   "b4966a60653acc49254b168c6cc9c49eb36c54548e763617788aa4f252a29f21")
    with tarfile.open(path) as archive:
        src = archive.extractfile("drv_dsl_cpe_api-4.17.18.6/src/device/drv_dsl_cpe_msg_vrx.c")
        return {m[1].decode(): i for i, line in enumerate(src, 1)
                if (m := re.match(rb"DSL_Error_t DSL_DRV_VRX_(BitAllocationTableGet|GainAllocationTableGet|SendMsgSnrGet)\(", line))}


def trace_matches(lines, labels):
    """Match explicit transmitted state names, retaining each side and restart."""
    observed = []
    for line in lines:
        match = re.match(r"\s*(\d+\.\d+) ms  ([CR])-(PILOT1A?|REVERB[1-5]|MEDLEY|SHOWTIME)\b", line)
        if not match:
            continue
        ms, side, state = match.groups()
        label = {"SHOWTIME": "SHOW_TIME", "PILOT1A": "PILOT1"}.get(state, state)
        if label in labels:
            observed.append(dict(simulated_ms=float(ms), side=side, state=state, label=label))
    if not observed:
        raise ValueError("no matching gdmt_init.py trace events")
    return observed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, help="stdout from gdmt_init.py")
    args = parser.parse_args()
    builds = {
        "STD": "c2e6823e7d95b0a3ce274e3b8440bc90ec78d9589834ab2f6e0205e8a68875ba",
        "modem_8": "daa37a949c445b7a81a5c92abb5b3893f14eb7132a428c4f70b2a47ec995708d",
        "modem_9": "97acf44a2718d7ae92512ffa82b107d7690da18ded8c12e274928c87bd52710e",
    }
    try:
        if args.trace:
            with args.trace.open() as lines:
                print(json.dumps(trace_matches(lines, fritz()["labels"]), indent=2))
            raise SystemExit(0)
        print(json.dumps(dict(vigor=[vigor(k, v) for k, v in builds.items()],
                              vrx_source_lines=driver(), fritz7390=fritz()), indent=2))
    except (OSError, ValueError) as error:
        raise SystemExit(f"{error} (see docs/FIRMWARE.md)")
