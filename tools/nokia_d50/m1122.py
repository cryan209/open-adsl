"""Trigger C-TONES from the D50 model during a Nokia 2230 PCM handshake."""
import argparse
from pathlib import Path

from ghs import FS
from ghs_pcm import BLOCK, FLIP
from .activation import bin_value, tone_power

CENTRES = (9, 17, 25)
BINS = sorted({k + offset for k in (*CENTRES, 8) for offset in (-2, 0, 2)})


def qualifies(centre, neighbours):
    """14-POTS 0xcca4..0xccc4 compares the centre to both flanking bins."""
    return centre > 10000 and centre >> 2 > neighbours


class Monitor:
    """Run three candidate centre settings in parallel on the same wire."""

    def __init__(self, scale=8192):
        self.scale = scale
        self.blocks = 0
        self.runs = dict.fromkeys((*CENTRES, 8), 0)
        self.hits = {k: [] for k in self.runs}
        self.quiet = 0
        self.missing = 0
        self.reference = None
        self.reversals = []
        self.request = None
        self.silence = None
        self.reacquired = None

    def detect_request(self, samples):
        """Issue one request event on the third qualifying phase reversal."""
        self(samples)
        return self.request == self.blocks

    def __call__(self, samples):
        if len(samples) != BLOCK:
            raise ValueError("expected a G.hs grid period")
        self.blocks += 1
        # Annex A upstream is confined below bin 32. Sample one point
        # in four on this band-limited bench, keeping exactly one period.
        pcm = [max(-32768, min(32767, round(x * self.scale))) for x in samples[::4]]
        bins = {k: bin_value(pcm, k) for k in BINS}
        power = {k: tone_power(int(v.real), int(v.imag)) for k, v in bins.items()}
        for k in self.runs:
            good = qualifies(power[k], power[k-2] + power[k+2])
            self.runs[k] = self.runs[k] + 1 if good else 0
            if self.runs[k] == 9:
                self.hits[k].append(self.blocks)

        # Bench cross-check, separate from the recovered D50 energy gate.
        # Check the request cadence before accepting a quiet gap and R-TONE1.
        if self.request is None:
            if min(self.runs[k] for k in CENTRES) >= 9:
                self.missing = 0
                current = bins[17]
                if self.reference is not None and (current * self.reference.conjugate()).real < 0:
                    if self.reversals and abs(self.blocks - self.reversals[-1] - FLIP) > 3:
                        self.reversals.clear()
                    self.reversals.append(self.blocks)
                    if len(self.reversals) == 3:
                        self.request = self.blocks
                self.reference = current
            elif max(self.runs[k] for k in CENTRES) == 0:
                self.missing += 1
            if self.missing >= 9:
                self.reversals.clear()
                self.reference = None
        elif self.silence is None:
            self.quiet = self.quiet + 1 if max(power[k] for k in CENTRES) <= 10000 else 0
            if self.quiet * BLOCK * 1000 >= 50 * FS:
                self.silence = self.blocks
        elif self.reacquired is None and min(self.runs[k] for k in CENTRES) >= 9:
            self.reacquired = self.blocks


def run(rom, *, gain=-0.7, noise=0.002, scale=8192):
    from tools.nokia.ghs import late_slot1, pcm_transaction

    monitor = Monitor(scale)
    remote, central = pcm_transaction(late_slot1(rom.read_bytes()), gain=gain, noise=noise,
                                      reverse_gain=0.8, reverse_delay=511,
                                      central_request_detector=monitor.detect_request)
    return monitor, remote, central


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rom", type=Path)
    parser.add_argument("--gain", type=float, default=-0.7)
    parser.add_argument("--noise", type=float, default=0.002)
    parser.add_argument("--scale", type=int, default=8192)
    args = parser.parse_args()
    monitor, remote, central = run(**vars(args))
    print(remote.mode, monitor.blocks, "received blocks")
    print("Central startup", central.startup.trace)
    from ghs_negotiation import AnnexA
    print("Agreed selection", " + ".join(flag.name for flag in AnnexA
                                         if remote.negotiation.selection & flag))
    print("Messages", remote.negotiation.trace)
    for k, hits in monitor.hits.items():
        print(f"bin {k} first qualifying run ends", f"{hits[0]*BLOCK*1000/FS:.3f} ms" if hits else "never")
    for label, block in (("request cadence", monitor.request), ("50 ms quiet", monitor.silence),
                         ("A43 reacquisition", monitor.reacquired)):
        print(label, f"{block*BLOCK*1000/FS:.3f} ms" if block else "absent")
