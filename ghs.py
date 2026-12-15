"""Offline ITU-T G.994.1 (06/99) A43 waveform and frame primitives."""
import argparse
from array import array
from enum import Enum
import math
import sys
import wave

FS = 1_104_000
GRID = 4312.5
CARRIERS = {"r": (9, 17, 25), "c": (40, 56, 64)}
CARRIER_SETS = {"A": CARRIERS,
                "B": {"r": (37, 45, 53), "c": (72, 88, 96)},
                "C": {"r": (7, 9), "c": (12, 14, 64)}}
SPS = 2048  # 8 grid periods
REVERSAL = 17_664  # 16 ms
FLAG, ESC = 0x7e, 0x7d
GALF = FLAG ^ 0xff


class Signal(str, Enum):
    SILENCE = "silence"
    R_REQUEST = "R-TONES-REQ"
    C_TONES = "C-TONES"
    R_TONE = "R-TONE1"
    C_GALF = "C-GALF1"
    R_FLAG = "R-FLAG1"
    C_FLAG = "C-FLAG1"


STARTUP_SIGNALS = {
    Signal.R_REQUEST: ("r", None),
    Signal.C_TONES: ("c", None),
    Signal.R_TONE: ("r", None),
    Signal.C_GALF: ("c", GALF),
    Signal.R_FLAG: ("r", FLAG),
    Signal.C_FLAG: ("c", FLAG),
}
DEFAULT_STARTUP = {"r": Signal.R_REQUEST, "c": Signal.C_TONES}
MIN_PATTERN_OCTETS = 2  # Bench detection threshold.


def tones(side):
    return tuple(n * GRID for n in CARRIERS[side])


def _startup_signal(side, signal):
    signal = DEFAULT_STARTUP[side] if signal is None else signal.upper()
    if signal not in STARTUP_SIGNALS or STARTUP_SIGNALS[signal][0] != side:
        raise ValueError(f"{signal} is not a startup signal for side {side}")
    return signal, STARTUP_SIGNALS[signal][1]


def startup(side, milliseconds=128, *, signal=None):
    """Generate an ideal, isolated A43 startup signal."""
    signal, octet = _startup_signal(side, signal)
    sample_count = round(FS * milliseconds / 1000)
    if octet is not None:
        octets = (sample_count - SPS) // (8 * SPS)
        if octets < MIN_PATTERN_OCTETS:
            raise ValueError("duration must fit a reference symbol and two octets")
        return modulate(side, bytes([octet]) * octets)
    values = table(side)
    reversals = signal == Signal.R_REQUEST
    return [values[n & 255] * (-1 if reversals and n // REVERSAL % 2 else 1)
            for n in range(sample_count)]


def carriers(side, annexes="A"):
    """Union of the carrier sets for `annexes` (e.g. "A" or "ABC"), sorted.

    G.994.1 §6.2 modulates every carrier set a station sends with the same
    bits, so one transmitter can offer several modes at once.
    """
    return tuple(sorted({k for annex in annexes for k in CARRIER_SETS[annex][side]}))


def table(side, annex="A"):
    # Per-carrier level stays fixed (§6.1 limits power per carrier), so
    # more carrier sets raise the total.
    return [sum(math.cos(math.tau * k * n / 256) for k in carriers(side, annex)) / 3
            for n in range(256)]


def fcs(data):
    """Reflected HDLC CRC; serialize the result low byte first."""
    reg = 0xffff
    for octet in data:
        reg ^= octet
        for _ in range(8):
            reg = (reg >> 1) ^ (0x8408 if reg & 1 else 0)
    return reg ^ 0xffff


def frame(segment):
    if not segment:
        raise ValueError("empty segment")
    body = bytearray()
    for b in segment + fcs(segment).to_bytes(2, "little"):
        if b in (FLAG, ESC):
            body.extend((ESC, b ^ 0x20))
        else:
            body.append(b)
    return bytes([FLAG]) * 3 + body + bytes([FLAG]) * 2


def unframe(wire):
    """Decode one complete isolated frame, rejecting aborts and bad CRC."""
    if not wire.startswith(b"~~~") or not wire.endswith(b"~~"):
        raise ValueError("missing frame flags")
    inner = wire.strip(b"~")
    body = bytearray()
    cursor = iter(inner)
    for b in cursor:
        if b == FLAG:
            raise ValueError("unexpected flag")
        if b == ESC:
            b = next(cursor, None)
            if b is None or b == FLAG:
                raise ValueError("truncated escape or aborted frame")
            b ^= 0x20
        body.append(b)
    if len(body) < 3 or fcs(body[:-2]) != int.from_bytes(body[-2:], "little"):
        raise ValueError("bad FCS or short frame")
    return bytes(body[:-2])


class BitLane:
    """One DBPSK sampling phase with flag-derived octet alignment."""
    def __init__(self, decode_frame=unframe):
        self.decode_frame = decode_frame
        self.reset()

    def reset(self):
        self.shift = self.fill = self.flags = self.count = 0
        self.body = bytearray()
        self.pending = self.wire = None

    def bit(self, bit):
        if bit is None:
            self.reset()
            return None
        self.shift = ((self.shift >> 1) | (bit << 7)) & 255
        self.fill = min(8, self.fill + 1)
        if self.fill < 8:
            return None
        if not self.flags:
            self.flags = int(self.shift == FLAG)
            self.count = 0
            return None
        self.count += 1
        if self.count != 8:
            return None
        self.count = 0
        octet = self.shift
        if octet == FLAG:
            result, self.pending = self.pending, None
            if self.body and self.flags >= 3:
                try:
                    wire = b"~~~" + bytes(self.body) + b"~~"
                    candidate = self.decode_frame(wire)
                    if len(candidate) >= 2:  # G.994.1 §3.7: four octets including FCS.
                        self.pending = candidate
                        self.wire = wire
                except ValueError:
                    pass
            self.flags = self.flags + 1 if not self.body else 1
            self.body.clear()
            return result
        self.pending = None
        self.body.append(octet)
        if len(self.body) > 2048:  # Lab buffer limit, not a profile definition.
            self.reset()
        return None


def modulate(side, data):
    """DBPSK modulation with a known reference symbol for offline vectors."""
    symbol = table(side) * (SPS // 256)
    inverse = [-x for x in symbol]
    out = list(symbol)
    negative = 0
    for octet in data:
        for n in range(8):
            negative ^= (octet >> n) & 1
            out.extend(inverse if negative else symbol)
    return out


def correlators(side, annex="A"):
    return [(tuple(math.cos(math.tau * k * n / 256) for n in range(256)),
             tuple(math.sin(math.tau * k * n / 256) for n in range(256)))
            for k in carriers(side, annex)]


def project(samples, offset, length, refs):
    folded = [0.0] * 256
    for n in range(length):
        folded[n & 255] += samples[offset + n]
    return [complex(sum(x * y for x, y in zip(folded, c)),
                    sum(x * y for x, y in zip(folded, s))) * (2 / length)
            for c, s in refs]


def inspect_startup(side, samples, offset=0, *, signal=None):
    """Check an aligned startup vector for the requested signal."""
    signal, octet = _startup_signal(side, signal)
    if octet is not None:
        data = demodulate(side, samples, offset)
        matches = data.count(octet)
        return {"present": len(data) >= MIN_PATTERN_OCTETS and matches == len(data),
                "octets": len(data), "matches": matches}

    if offset < 0 or len(samples) - offset < 2 * REVERSAL:
        raise ValueError("need two complete 16 ms windows")
    refs = correlators(side)
    windows = [project(samples, i, REVERSAL, refs)
               for i in range(offset, len(samples) - REVERSAL + 1, REVERSAL)]
    # A window starts at the same carrier phase every 16 ms (69 grid periods).
    levels = [min(abs(row[k]) for row in windows) for k in range(3)]
    reversals = [sum((a[k].conjugate() * b[k]).real < 0
                     for a, b in zip(windows, windows[1:]))
                 for k in range(3)]
    expected_reversals = len(windows) - 1 if signal == Signal.R_REQUEST else 0
    present = all(x >= 0.015 for x in levels) and all(n == expected_reversals for n in reversals)
    return {"present": present, "windows": len(windows),
            "levels": levels, "reversals": reversals}


def demodulate(side, samples, offset=0):
    """Aligned, offline DBPSK receive with per-carrier differential combining."""
    count = len(samples) - offset - SPS
    if offset < 0 or count < 0 or count % (8 * SPS):
        raise ValueError("expected a reference symbol and whole octets")
    refs = correlators(side)
    previous = project(samples, offset, SPS, refs)
    out = bytearray(count // (8 * SPS))
    for bit, i in enumerate(range(offset + SPS, len(samples), SPS)):
        current = project(samples, i, SPS, refs)
        score = sum((a.conjugate() * b).real for a, b in zip(previous, current))
        if abs(score) < 1e-6:
            raise ValueError("insufficient differential signal")
        out[bit // 8] |= int(score < 0) << (bit % 8)
        previous = current
    return bytes(out)


def write_wav(path, samples):
    pcm = array("h", (round(max(-1, min(1, x)) * 32767) for x in samples))
    if sys.byteorder != "little":
        pcm.byteswap()
    with wave.open(path, "wb") as f:
        f.setparams((1, 2, FS, 0, "NONE", "not compressed"))
        f.writeframes(pcm.tobytes())


def read_wav(path):
    with wave.open(path, "rb") as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, FS):
            raise ValueError("expected mono signed 16-bit PCM at 1104000 samples/s")
        pcm = array("h")
        pcm.frombytes(f.readframes(f.getnframes()))
    if sys.byteorder != "little":
        pcm.byteswap()
    return [x / 32768 for x in pcm]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("op", choices=("generate", "inspect", "encode", "decode"))
    p.add_argument("side", choices=CARRIERS)
    p.add_argument("wav")
    p.add_argument("--signal", type=str.upper, choices=[signal.value for signal in STARTUP_SIGNALS],
                   help="startup signal for generate or inspect")
    p.add_argument("--hex", default="7e7d1234", help="message segment for encode")
    p.add_argument("--offset", type=int, default=0, help="known onset sample for receive")
    a = p.parse_args()
    if a.signal and a.op not in ("generate", "inspect"):
        p.error("--signal requires generate or inspect")
    try:
        if a.op == "generate":
            write_wav(a.wav, startup(a.side, signal=a.signal))
        elif a.op == "inspect":
            info = inspect_startup(a.side, read_wav(a.wav), a.offset, signal=a.signal)
            print(info)
            return not info["present"]
        elif a.op == "encode":
            write_wav(a.wav, modulate(a.side, frame(bytes.fromhex(a.hex))))
        else:
            print(unframe(demodulate(a.side, read_wav(a.wav), a.offset)).hex())
    except (ValueError, OSError, wave.Error) as exc:
        p.exit(2, f"{exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
