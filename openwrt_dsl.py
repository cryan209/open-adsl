"""Compare an OpenWrt Lantiq / go-dsl snapshot with the G.dmt allocator."""
import argparse
import json
import math
import re

import bitloading as bl


def sections(text):
    """Read only named data fields. Never execute commands from a snapshot."""
    result = {}
    parts = re.split(r"(?m)^# [^\n]+ # (\w+)[ \t]*\r?$", text)
    for name, body in zip(parts[1::2], parts[2::2]):
        if name in result:
            raise ValueError(f"duplicate {name} section")
        fields = re.split(r"\b(\w+)\s*=\s*", body)
        result[name] = {key: value.strip() for key, value in zip(fields[1::2], fields[2::2])}
    return result


def vector(row):
    if row.get("nReturn") != "0" or row.get("nNumData") == "0":
        return []
    tokens = row["nData"].strip('()"').split()
    if len(tokens) != int(row["nNumData"]) or len(tokens) > 8192:
        raise ValueError("truncated or oversized tone data")
    if any(not re.fullmatch(r"[0-9a-fA-F]{1,2}", token) for token in tokens):
        raise ValueError("expected hexadecimal tone bytes")
    return [int(token, 16) for token in tokens]


def mode(row):
    if row.get("nReturn") != "0":
        raise ValueError("modem did not report a mode")
    prefix = "XTSE" if "XTSE1" in row else "ATSE"
    values = [int(row[prefix+str(i)], 16) for i in range(1, 9)]
    if any(values[1:]) or values[0] not in (4, 8, 16, 32):
        raise ValueError("expected one active G.992.1 Annex A or B mode")
    return ("A" if values[0] < 16 else "B", values[0] in (8, 32))


def compare_tones(info, bits, snr_db, margin, trellis):
    """Compare native per-tone values after modem-specific SNR decoding."""
    pairs = []
    gap = bl.coding(trellis)["gap_db"]
    for k, loaded in enumerate(bits):
        if loaded and snr_db[k] is not None:
            db = snr_db[k]
            estimate = bl.tone_bits(db, margin_db=margin, gap_db=gap)
            pairs.append(dict(tone=k, snr_db=db, modem=loaded, estimate=estimate))
    info.update(compared=len(pairs), unavailable=info["active_tones"]-len(pairs), tones=pairs)
    if pairs:
        info["mean_absolute_error_bits"] = sum(abs(p["modem"]-p["estimate"]) for p in pairs)/len(pairs)


def compare(text, margin=6., trellis=False):
    if not math.isfinite(margin):
        raise ValueError("margin must be finite")
    rows = sections(text)
    if ("FinalMode" in rows) != ("FinalLineState" in rows):
        raise ValueError("incomplete final modem status")
    for key in ("LineState", "FinalLineState"):
        if key == "FinalLineState" and key not in rows:
            continue  # go-dsl records a single status
        if rows[key].get("nReturn") != "0" or int(rows[key]["nLineState"], 16) != 0x801:
            raise ValueError("need SHOWTIME with TC sync")
    annex, overlap = mode(rows["G997_XTUSystemEnablingStatus"])
    if "FinalMode" in rows and mode(rows["FinalMode"]) != (annex, overlap):
        raise ValueError("mode changed during capture")
    report = dict(annex=annex, overlap=overlap, margin_db=margin, trellis=trellis)
    for side, name in (("US", "upstream"), ("DS", "downstream")):
        row = rows["G997_ChannelStatus_"+side]
        rate = int(row.get("ActualNetDataRate", row.get("ActualDataRate", "0")))
        if row.get("nReturn") != "0" or rate <= 0:
            raise ValueError(f"missing {name} net rate")
        report[name] = info = dict(net_bps=rate)
        bits = vector(rows.get("G997_BitAllocationNscShort_"+side, {}))
        snr = vector(rows.get("G997_SnrAllocationNscShort_"+side, {}))
        if not bits:
            info["comparison"] = "no bit allocation"
            continue
        size = 256 if side == "DS" else (32 if annex == "A" else 64)
        pilot = 64 if annex == "A" else 96
        if (len(bits) < size or bits[0] or any(bits[size:]) or
                any(b > 15 for b in bits) or (side == "DS" and bits[pilot])):
            raise ValueError(f"invalid G.dmt {name} bit table")
        active = [k for k, b in enumerate(bits) if b]
        if not active:
            raise ValueError(f"empty {name} bit table")
        info.update(active_tones=len(active), coded_bits_per_symbol=sum(bits))
        if not any(snr) or len(snr) <= active[-1]:
            info["comparison"] = "no complete SNR vector"
            continue
        compare_tones(info, bits, [None if v == 255 else v/2 - 32 for v in snr], margin, trellis)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=argparse.FileType("r"), help="raw snapshot or - for stdin")
    p.add_argument("--margin", type=float, default=6.)
    p.add_argument("--trellis", action="store_true")
    args = p.parse_args()
    try:
        report = compare(args.snapshot.read(), args.margin, args.trellis)
    except (KeyError, ValueError, OSError) as error:
        p.exit(1, f"Invalid modem snapshot: {error}\n")
    json.dump(report, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
