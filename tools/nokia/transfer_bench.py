"""Reproduce the Nokia-assisted G.dmt PCM payload performance check."""
from argparse import ArgumentParser
from collections import defaultdict
from contextlib import contextmanager, ExitStack
from hashlib import sha256
from math import ceil, isfinite
from pathlib import Path
from random import Random
from time import monotonic, process_time_ns
from unittest.mock import patch

import dmt
from gdmt_init import Endpoint, Profile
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


@contextmanager
def cpu_meter(enabled):
    """Collect CPU time spent running each SHOWTIME generator, not waiting."""
    timings = defaultdict(list)

    def measure(fn):
        def measured(self, *args, **kwargs):
            gen = fn(self, *args, **kwargs)
            value = None
            while True:
                start = process_time_ns()
                try:
                    event = gen.send(value)
                except StopIteration as stop:
                    return stop.value
                timings[self.side, fn.__name__].append(process_time_ns() - start)
                value = yield event
        return measured

    with ExitStack() as stack:
        if enabled:
            for method in ("send_data", "receive_data"):
                stack.enter_context(patch.object(Endpoint, method, measure(getattr(Endpoint, method))))
        yield timings


def report_cpu(timings):
    """Approximate CPU demand by 69-symbol blocks; not a deadline test."""
    symbols = 69
    budget = 1000 * SUPERFRAME_S
    for side in ("C", "R"):
        tx, rx = timings[side, "send_data"], timings[side, "receive_data"]
        # Leave the first block (includes on-demand lookup table construction)
        # and any final partial block out of the steady-state measurement.
        blocks = [(sum(tx[i:i+symbols]) + sum(rx[i:i+symbols])) / 1e6
                  for i in range(symbols, min(len(tx), len(rx)) - symbols + 1, symbols)]
        if blocks:
            p95 = sorted(blocks)[ceil(0.95 * len(blocks)) - 1]
            over = sum(x > budget for x in blocks)
            print(f"ATU-{side} CPU per TX+RX superframe: "
                  f"mean={sum(blocks)/len(blocks):.2f} ms, p95={p95:.2f} ms, "
                  f"max={max(blocks):.2f} ms, {over}/{len(blocks)} over {budget:g} ms; "
                  "offline, excludes first block and I/O")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("rom", type=Path, help="original Nokia Gx1x2230.R04 update")
    parser.add_argument("--down-bytes", type=int, default=65536)
    parser.add_argument("--up-bytes", type=int, default=65536)
    parser.add_argument("--superframes", type=int, default=56)
    parser.add_argument("--noise", type=float, default=0.0002)
    parser.add_argument("--cpu-budget", action="store_true",
                        help="report steady-state TX+RX CPU time by superframe")
    args = parser.parse_args()
    if min(args.down_bytes, args.up_bytes, args.superframes) < 1 or not isfinite(args.noise) or args.noise < 0:
        parser.error("use positive transfer sizes and superframes, and nonnegative noise")
    down, up = make_packets(args.down_bytes, 913), make_packets(args.up_bytes, 914)
    print(f"Rust kernels: {'on' if dmt.native() else 'off'}", flush=True)
    start = monotonic()
    with cpu_meter(args.cpu_budget) as timings:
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
    if args.cpu_budget:
        report_cpu(timings)
    if not ok:
        print(f"Link reasons: {result.central_reason!r}, {result.remote_reason!r}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
