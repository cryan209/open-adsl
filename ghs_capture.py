"""Bench detector for Annex A G.hs R-TONES-REQ in an unaligned mono PCM WAV.

G.994.1 §11.1.1, Figure 14: the remote sends three A43 tones with
synchronous phase reversals at 16 ms intervals. This is not a sync test.
"""
import argparse
import json
import math
import sys
import wave
from array import array

TONES = (38_812.5, 73_312.5, 107_812.5)


def request_edges(samples, rate):
    """Return timestamps in seconds of a candidate run, or an empty list."""
    if rate < 1_000_000:
        raise ValueError("capture must be at least 1 MS/s")
    # Opening and closing projections are only 4 ms long. Using their
    # absolute phase removes nominal rotation; ±200 ppm stays well below
    # 180 degrees of residual rotation across the 6 ms centre separation.
    ticks = len(samples) * 2000 // rate
    if ticks < 116:
        return []
    projections = []
    for hz in TONES:
        w = math.tau * hz / rate
        z = complex(math.cos(w), -math.sin(w))
        table = [z**j for j in range((rate + 1999) // 2000)]
        segments = []
        for t in range(ticks):
            a, b = round(t * rate / 2000), round((t + 1) * rate / 2000)
            phi = complex(math.cos(w * a), -math.sin(w * a))
            segments.append(sum(x * y for x, y in zip(samples[a:b], table)) * phi)
        projections.append(segments)

    candidates = set()
    for tick in range(10, ticks - 9):
        for p in projections:
            before = sum(p[tick - 10:tick - 2])
            after = sum(p[tick + 2:tick + 10])
            a, b = abs(before), abs(after)
            if min(a, b) * 500 / rate < 0.015:
                break
            if (before.conjugate() * after).real >= -0.60 * a * b:
                break
        else:
            candidates.add(tick)
    # Use four consecutive boundaries to distinguish a burst from an isolated
    # transient. Report the centre of the longest supported phase range.
    runs = []
    for tick in sorted(candidates):
        if tick - 32 in candidates:
            continue
        end = tick
        while end + 32 in candidates:
            end += 32
        if end - tick >= 96:
            runs.append((tick, end))
    if not runs:
        return []
    length = max(end - start for start, end in runs)
    starts = [start for start, end in runs if end - start == length]
    # Only combine nearby estimates of the same first boundary.
    start = starts[0]
    start = max(t for t in starts if t - start < 8) / 2 + start / 2
    return [(start + step) / 2000 for step in range(0, length + 1, 32)]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("wav", help="mono 16-bit PCM, at least 1 MS/s; trim to about 0.5 s")
    args = p.parse_args()
    try:
        with wave.open(args.wav, "rb") as f:
            rate = f.getframerate()
            if f.getsampwidth() != 2 or f.getnchannels() != 1:
                raise ValueError("expected mono signed 16-bit PCM")
            if f.getnframes() > 3 * rate:
                raise ValueError("trim capture to at most 3 seconds")
            data = array("h", f.readframes(f.getnframes()))
        if sys.byteorder != "little":
            data.byteswap()
        edges = request_edges([x / 32768 for x in data], rate)
    except (OSError, ValueError, EOFError, wave.Error) as e:
        p.error(str(e))
    print(json.dumps({"candidate": bool(edges), "phase_edges_s": edges}))
    return 0 if edges else 1


if __name__ == "__main__":
    sys.exit(main())
