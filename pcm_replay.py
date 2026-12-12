"""Offline G.dmt ATM receiver for aligned Annex A/B/C float32 PCM captures."""
import argparse
import hashlib
from itertools import islice
import json
import math
from pathlib import Path
import struct

import aal5
import annex_c as ac
import atm
import bitloading as bl
import dmt
import gdmt_data as data
import gdmt_init as init
import psd
import trellis

BLOCK = struct.Struct("<544f")


def record(symbols, filename, *, append=False):
    """Pass through received PCM while writing a sample-only file."""
    with filename.open("ab" if append else "xb") as output:
        for symbol in symbols:
            output.write(BLOCK.pack(*symbol))
            yield symbol


def blocks(filename):
    with filename.open("rb") as source:
        while True:
            buf = source.read(BLOCK.size)
            if not buf:
                return
            if len(buf) != BLOCK.size:
                raise ValueError(f"partial symbol in {filename.name}")
            symbol = BLOCK.unpack(buf)
            if not all(map(math.isfinite, symbol)):
                raise ValueError("non-finite PCM")
            yield symbol


def single_map_frames(symbols, training, side, annex, table, coded):
    """Estimate the channel from the remote MEDLEY before decoding data."""
    direction = "down" if side == "C" else "up"
    low = 65 if annex == "B" else 33
    active = [i for i, entry in enumerate(table, 1) if entry.bits]
    pilot = 96 if annex == "B" else 64
    if side == "C" and pilot in active:
        raise ValueError("downstream pilot carries payload")
    if any(e.bits == 1 or (e.bits and not e.gain) for e in table):
        raise ValueError("invalid bit allocation or gain")
    sums = dict.fromkeys(active, 0j)
    count = 0
    for i, symbol in enumerate(training):
        ref = init.medley_bins(direction, i, low, annex)
        received = dmt.spectrum(symbol[dmt.CP:])
        for k in active:
            if k not in ref:
                raise ValueError(f"tone {k} outside the FDM training band")
            sums[k] += received[k] / ref[k]
        count += 1
    if count < 2 or not all(sums.values()):
        raise ValueError("missing MEDLEY channel estimate")
    gains = {k: z/count for k, z in sums.items()}
    decode = trellis.decode if coded else data.unmap_frame
    sync = psd.sync_bins(side, table, psd.gsync(table), annex)
    energy = sum(abs(sync[k])**2 for k in active)
    for index, symbol in enumerate(symbols):
        z = dmt.spectrum(symbol[dmt.CP:])
        points = {k: z[k]/gains[k] for k in active}
        if index % 69 == 68:
            score = sum((points[k]*sync[k].conjugate()).real for k in active)
            if score < .5*energy:
                raise ValueError(f"sync correlation failed at symbol {index}")
        else:
            yield decode(points, table)


def hyperframes(symbols, training, side, maps, cfg, coded):
    gains, _, _ = ac.analyze(side, training, maps.dual)
    if not all(gains.get(k) for table in (maps.far, maps.near)
               for k, entry in enumerate(table, 1) if entry.gain):
        raise ValueError("missing channel estimate for enabled carrier")
    receiver = ac.Hyperframe(maps, cfg.fast.n, cfg.interleaved.n, coded)
    while True:
        group = list(islice(symbols, ac.SYMBOLS))
        if not group:
            return
        yield from receiver.receive(group, gains)
        if any(score < .5 for score in receiver.scores.values()):
            raise ValueError("FEXT sync correlation failed")


def replay(directory):
    """Read only RX data. No access to transmit frames or simulated path gains."""
    root = Path(directory)
    m = json.loads((root/"link.json").read_text())
    annex, side, coded = m["annex"], m["side"], m["trellis"]
    if annex not in ("A", "B", "C") or side not in ("C", "R") or type(coded) is not bool:
        raise ValueError("invalid profile")
    if m["sample_rate"] != 2208000 or m["framing"] != 3:
        raise ValueError("expected 2.208 MS/s, mode 3")
    size, parity, depth, span = (m[key] for key in ("payload_bytes", "parity", "depth", "span"))
    if (not all(type(v) is int for v in (size, parity, depth, span))
            or not 1 <= size <= 254 or parity not in range(0, 17, 2)
            or depth not in (1, 2, 4, 8, 16, 32, 64) or span not in (1, 2, 4, 8, 16)):
        raise ValueError("unsupported interleaved bearer parameters")
    cfg = data.framing(3, [0], [size], 0, 0, parity, depth, span)
    if cfg.interleaved.codeword > 255:
        raise ValueError("oversized codeword")
    payload = bytes.fromhex(m["bits_gains"])
    source = root/"showtime.f32le"
    group = ac.SYMBOLS if annex == "C" else 69
    length = source.stat().st_size
    if not length or length % (BLOCK.size * group):
        raise ValueError("expected whole SHOWTIME groups")
    symbols = blocks(source)
    medley = root/"medley.f32le"
    if annex == "C" and medley.stat().st_size > 49152 * BLOCK.size:
        raise ValueError("too many Annex C MEDLEY symbols")
    training = blocks(medley)
    if annex == "C":
        maps = ac.Bitmaps.decode(side, payload)
        frames = hyperframes(symbols, training, side, maps, cfg, coded)
    else:
        table = bl.decode(ac.sender(side), payload, annex=annex)
        if ac.widths(table, coded) != cfg.bytes*8:
            raise ValueError("B&G width disagrees with framing")
        frames = single_map_frames(symbols, training, side, annex, table, coded)
    deframer = data.Deframer(cfg)
    packets = []
    receiver = aal5.Reassembler(m["vci"], m.get("vpi", 0))

    def accept(cell):
        packet = receiver.push(cell)
        if packet is not None:
            packets.append(hashlib.sha256(packet).hexdigest())

    sink = atm.Delineator()
    sink.on_cell = accept
    for frame in frames:
        for report in deframer.push(frame):
            if report.erased:
                sink.lose_alignment()
            elif report.buffer == "interleaved":
                sink.push(report.bearer)
    return dict(annex=annex, side=side, packets_sha256=packets, cells=sink.user_cells,
                crc_errors=deframer.count("crc_errors"), uncorrectable=deframer.count("uncorrectable"),
                hec_errors=sink.hec_errors, aal5_errors=receiver.errors,
                partial=bool(receiver.pending or receiver.discarding))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--expect", type=Path, action="append", help="expected AAL5 packet, repeat in order")
    args = p.parse_args()
    try:
        result = replay(args.directory)
        if args.expect:
            expected = [hashlib.sha256(path.read_bytes()).hexdigest() for path in args.expect]
            result["matched"] = result["packets_sha256"] == expected
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        p.exit(1, f"Invalid capture: {exc}\n")
    print(json.dumps(result, indent=2))
    if (not result["packets_sha256"] or not result.get("matched", True) or
            any(result[k] for k in ("crc_errors", "hec_errors", "uncorrectable", "aal5_errors", "partial"))):
        p.exit(1, "No complete clean payload match.\n")


if __name__ == "__main__":
    main()
