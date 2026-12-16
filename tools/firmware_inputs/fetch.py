"""Download exact firmware inputs into the ignored lab directory; never execute them."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.request import Request, urlopen


MANIFEST = Path(__file__).with_name("legacy.json")
ROOT = Path(__file__).resolve().parents[2] / "specs/pdfs/dsl-cpe/local"


def matches(entry, file):
    return (file.stat().st_size == entry["bytes"]
            and hashlib.sha256(file.read_bytes()).hexdigest() == entry["sha256"])


def fetch(entry, root, check_only=False):
    path = root / entry["path"]
    if path.exists():
        if not matches(entry, path):
            raise ValueError("existing file differs; move it aside to fetch a fresh copy")
        return
    if check_only:
        raise FileNotFoundError("not downloaded")
    path.parent.mkdir(parents=True, exist_ok=True)
    request = Request(entry["url"], headers={"User-Agent": "OpenADSL/1.0 firmware-reference"})
    limit = entry["bytes"]
    encoded = entry.get("encoding") == "base64"
    if encoded:
        limit = 4 * ((limit + 2) // 3)
    with urlopen(request, timeout=35) as response:
        data = response.read(limit + 1)
    if encoded:
        data = base64.b64decode(data, validate=True)
    if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("download did not match the expected size and SHA-256")
    with tempfile.NamedTemporaryFile(dir=path.parent) as pending:
        pending.write(data)
        pending.flush()
        # Linking creates the destination only if another process did not
        # put a file there while this download was in flight.
        os.link(pending.name, path)


def main():
    entries = json.loads(MANIFEST.read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family", choices=["all", *sorted({e["family"] for e in entries})])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check-only", action="store_true", help="verify local files without networking")
    args = parser.parse_args()
    failed = False
    for entry in entries:
        if args.family not in ("all", entry["family"]):
            continue
        try:
            fetch(entry, args.root, args.check_only)
            print(f"OK {entry['path']}")
        except (ValueError, OSError) as exc:
            failed = True
            print(f"{entry['path']}: {exc}", file=sys.stderr)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
