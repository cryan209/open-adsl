"""Discover the G.dmt annex over G.hs, then initialize it to SHOWTIME.

Each peer offers several annexes. One G.hs session selects the annex
(ghs_pcm.py), and the bench for that annex continues from the same
session: gdmt_init.py for Annex A and B, annex_c_bench.py for Annex C.
One AAL5 packet is sent in each direction and checked on arrival.
"""

import argparse

import annex_c_bench
import gdmt_init
from ghs_negotiation import DEFAULT_CAPABILITIES
from ghs_pcm import parse_modes, simulate_negotiation

PACKET = bytes(range(256))


def modes(letters):
    return {annex: DEFAULT_CAPABILITIES for annex in parse_modes(letters)}


def run(remote_modes="ABC", central_modes="ABC", *, delay_samples=387, gain=1.0, noise=0.005,
        superframes=4, packet=PACKET):
    """Return (annex, detected, delivered), where detected maps each end to
    the carrier sets it heard and delivered maps "down"/"up" to whether the
    packet arrived intact."""
    remote, central = modes(remote_modes), modes(central_modes)
    ghs = simulate_negotiation(delay_samples, gain, noise,
                               remote_capabilities=remote, central_capabilities=central)
    r, c = ghs
    annex = r.negotiation.annex
    detected = {"R": r.rx.detected, "C": c.rx.detected}
    if annex == "C":
        down, up = annex_c_bench.run((packet,), (packet,), ghs=ghs)
        delivered = {name: report["packets"] == (packet,) and not report["aal5_errors"]
                     and not report["crc_errors"] and not report["uncorrectable"]
                     for name, report in (("down", down), ("up", up))}
        return annex, detected, delivered
    profile = gdmt_init.Profile(aal5_down=(packet,), aal5_up=(packet,),
                                showtime_superframes=superframes)
    result = gdmt_init.run(delay_samples, gain, noise, remote_capabilities=remote,
                           central_capabilities=central, profile=profile, ghs=ghs)
    if not result.showtime:
        raise RuntimeError(f"{result.central}: {result.central_reason}; "
                           f"{result.remote}: {result.remote_reason}")
    delivered = {name: tuple((counts or {}).get("aal5_packets", ())) == (packet,)
                 for name, counts in (("down", result.downstream), ("up", result.upstream))}
    return annex, detected, delivered


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--remote-modes", default="ABC", metavar="ANNEXES",
                   help="annexes the remote offers, most preferred first (default ABC)")
    p.add_argument("--central-modes", default="ABC", metavar="ANNEXES",
                   help="annexes the central offers (default ABC)")
    p.add_argument("--delay-samples", type=int, default=387, help="G.hs path samples")
    p.add_argument("--gain", type=float, default=1.0)
    p.add_argument("--noise", type=float, default=0.005)
    a = p.parse_args()
    try:
        annex, detected, delivered = run(a.remote_modes, a.central_modes,
                                         delay_samples=a.delay_samples, gain=a.gain, noise=a.noise)
    except (ValueError, RuntimeError) as exc:
        p.exit(1, f"{exc}\n")
    print(f"G.hs selected Annex {annex}; remote heard {''.join(sorted(detected['R'])) or 'none'}, "
          f"central heard {''.join(sorted(detected['C'])) or 'none'}")
    for direction, ok in delivered.items():
        print(f"{direction}stream AAL5 packet {'verified' if ok else 'FAILED'}")
    if not all(delivered.values()):
        p.exit(1, "Delivery incomplete or corrupt.\n")


if __name__ == "__main__":
    main()
