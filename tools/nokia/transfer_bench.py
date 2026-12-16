"""Reproduce the Nokia-assisted G.dmt PCM payload performance check."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from random import Random
from time import monotonic

import dmt
from gdmt_init import Profile
from performance import SUPERFRAME_S
from tools.nokia.ghs import late_slot1
from tools.nokia.training import run


def make_packets(size, seed):
    rng = Random(seed)
    data = rng.randbytes(size)
    sizes = (1500, 1492, 576, 64, 1500, 4096)
    packets = []
    offset = 0
    while offset < size:
        packet = data[offset:offset + sizes[len(packets) % len(sizes)]]
        packets.append(packet)
        offset += len(packet)
    return tuple(packets)

def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("rom", type=Path, help="original Nokia Gx1x2230.R04 update")
    parser.add_argument("--down-bytes", type=int, default=65536)
    parser.add_argument("--up-bytes", type=int, default=65536)
    parser.add_argument("--superframes", type=int, default=56)
    parser.add_argument("--noise", type=float, default=0.0002)
    args = parser.parse_args()
    if min(args.down_bytes, args.up_bytes, args.superframes) < 1 or args.noise < 0:
        parser.error("use positive transfer sizes and superframes, and nonnegative noise")
    down, up = make_packets(args.down_bytes, 913), make_packets(args.up_bytes, 914)
    print(f"Rust kernels: {'on' if dmt.native() else 'off'}", flush=True)
    start = monotonic()
    result, _ = run(
        late_slot1(args.rom.read_bytes()), monitor=True, native_reverb=True,
        native_rbg=True, native_rate1=True, native_rate1_timer=True,
        native_measurement_irq=True, shared_capabilities=True, native_rate_ra=True,
        native_rate2=True, allow_nokia_pilot=True, noise=args.noise,
        profile=Profile(up_margin=6, showtime_superframes=args.superframes,
                        aal5_down=down, aal5_up=up))
    elapsed = monotonic() - start
    print(f"{result.rates.get('down_kbps')}/{result.rates.get('up_kbps')} kbps, "
          f"{elapsed:.3f}s wall including training, "
          f"{args.superframes * SUPERFRAME_S:.3f}s of configured Showtime")
    ok = result.link_up and not (result.central_reason or result.remote_reason)
    for direction, counts, expected in (("down", result.downstream, down),
                                        ("up", result.upstream, up)):
        counts = counts or {}
        packets = counts.get("aal5_packets", ())
        errors = {k: counts.get(k) for k in ("crc_errors", "uncorrectable",
                                             "hec_errors", "aal5_errors")}
        passed = (packets == expected and all(n == 0 for n in errors.values())
                  and counts.get("aal5_partial") is False)
        print(f"{direction}: {len(packets)}/{len(expected)} packets, "
              f"{sum(map(len, packets))} bytes, exact={passed}, {errors}, "
              f"sha256={sha256(b''.join(packets)).hexdigest()}")
        ok = ok and passed
    if not ok:
        print(f"Link reasons: {result.central_reason!r}, {result.remote_reason!r}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
