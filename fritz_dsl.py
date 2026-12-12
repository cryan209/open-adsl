"""Compare a FRITZ!Box spectrum JSON or go-dsl export with G.dmt FDM loading."""
import argparse
import json
import math
from pathlib import Path
import re

from openwrt_dsl import compare_tones


def number(value):
    if type(value) is int or (isinstance(value, str) and re.fullmatch(r"\s*-?[0-9]+\s*", value)):
        return int(value)
    raise ValueError("expected an integer spectrum value")


def vector(port, kind, key, maximum):
    if number(port["TONES_PER_"+kind+"_VALUE"]) != 1:
        raise ValueError("grouped spectrum cannot provide per-tone measurements")
    values = port[key]
    if (not isinstance(values, list) or len(values) != 256 or
            number(port.get("MAX_"+kind+"_TONE", 0)) not in (0, 256)):
        raise ValueError("expected 256 G.dmt tones")
    result = [number(x) for x in values]
    if any(x < 0 or x > maximum for x in result):
        raise ValueError(f"invalid {kind} value")
    return result


def compare(text, annex, margin=6., trellis=False):
    if annex not in ("A", "B") or not math.isfinite(margin):
        raise ValueError("expected Annex A or B and a finite margin")
    if "////// DSL Spectrum" in text:
        text = text.split("////// DSL Spectrum", 1)[1].split("//////", 1)[0]
    root = json.loads(text)
    ports = root["port"] if "port" in root else root["data"]["ports"]
    if not isinstance(ports, list) or len(ports) != 1 or not isinstance(ports[0], dict):
        raise ValueError("expected a single DSL port")
    port = ports[0].get("us", ports[0])
    if not isinstance(port, dict):
        raise ValueError("invalid DSL port")
    bits = vector(port, "BAT", "ACT_BIT_VALUES", 15)
    raw = vector(port, "SNR", "ACT_SNR_VALUES", 255)
    # FRITZ!Box spectrum uses half dB directly, with zero for missing data.
    snr = [v/2 if v else None for v in raw]
    limit, pilot = (32, 64) if annex == "A" else (64, 96)
    pilots = port.get("PILOT_VALUES") or [port.get("PILOT", 0)]
    if not isinstance(pilots, list) or any(number(p) not in (0, pilot) for p in pilots):
        raise ValueError("unexpected pilot for selected annex")
    bands = port.get("BIT_BANDCONFIG") or port.get("BIT_US_BANDCONFIG")
    if not isinstance(bands, list) or not bands:
        raise ValueError("missing upstream bands")
    upstream = set()
    for band in bands:
        first, last = number(band["FIRST"]), number(band["LAST"])
        if not 0 <= first <= last < limit:
            raise ValueError("invalid upstream band")
        upstream.update(range(first, last+1))
    if bits[0] or bits[pilot] or any(bits[k] for k in range(limit+1) if k not in upstream):
        raise ValueError("unexpected DC, pilot or overlapping allocation")
    report = dict(annex=annex, overlap=False, margin_db=margin, trellis=trellis)
    for name in ("upstream", "downstream"):
        table = [b if (k in upstream) == (name == "upstream") else 0 for k, b in enumerate(bits)]
        if not any(table):
            raise ValueError(f"empty {name} allocation")
        info = dict(active_tones=sum(bool(b) for b in table), coded_bits_per_symbol=sum(table))
        compare_tones(info, table, snr, margin, trellis)
        report[name] = info
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--annex", choices=("A", "B"), required=True, help="confirmed G.992.1 annex")
    parser.add_argument("--margin", type=float, default=6.)
    parser.add_argument("--trellis", action="store_true")
    args = parser.parse_args()
    try:
        result = compare(args.snapshot.read_text(), args.annex, args.margin, args.trellis)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Invalid FRITZ!Box spectrum: {error}\n")
    print(json.dumps(result, indent=2))
