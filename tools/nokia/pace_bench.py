"""Pace a single ATU-C against captured G.dmt SHOWTIME PCM, without hardware.

Training and the remote modem run once off the clock. In the paced pass a
monotonic clock releases one input block each superframe and sets the output
deadline by the configured block allowance. Nothing generates remote PCM on that clock.
"""
from argparse import ArgumentParser
from array import array
from contextlib import ExitStack, contextmanager
from copy import copy, deepcopy
from math import ceil
from pathlib import Path
from time import monotonic_ns, sleep
from unittest.mock import patch

import dmt
from gdmt_init import Endpoint, Profile, SYMBOL
from gdmt_training import FS
from tools.nokia.ghs import late_slot1
from tools.nokia.training import run
from tools.nokia.transfer_bench import make_packets

SYMBOLS_PER_BLOCK = 69
BLOCK_SAMPLES = SYMBOLS_PER_BLOCK * SYMBOL
BLOCK_NS = BLOCK_SAMPLES * 1_000_000_000 // FS


def pace(blocks, execute, *, buffer_blocks=1, wake_guard_us=0, block_samples=BLOCK_SAMPLES,
         clock=monotonic_ns, wait=sleep):
    """Release by absolute time, counting missed output and stale input."""
    expired_input = 0
    wakeups, completion, misses = [], [], []
    period_numerator = block_samples * 1_000_000_000
    start = clock() + 2 * period_numerator // FS
    for block, work in enumerate(blocks):
        release = start + block * period_numerator // FS
        deadline = start + (block + buffer_blocks) * period_numerator // FS
        now = clock()
        while now < release:
            slack = release - now - 1000 * wake_guard_us
            if slack > 0:
                wait(slack / 1e9)
            now = clock()
        expired_input += now >= deadline and any(kind == "rx" for _, kind, _ in work)
        wakeups.append(now - release)
        execute(work)
        finished = clock()
        completion.append(finished - release)
        if finished > deadline:
            misses.append((block, (now - release) / 1e6, (finished - now) / 1e6))
    return expired_input, wakeups, completion, misses


class Capture:
    def __init__(self):
        self.events = []
        self.output = array("d")
        self.endpoint = None

    def save_endpoint(self, endpoint):
        if self.endpoint is None:
            self.endpoint = copy(endpoint)
            self.endpoint.rates = dict(endpoint.rates)
            self.endpoint.trace = []
            self.endpoint._maintenance = None
            self.endpoint.showtime_exit = None

    @contextmanager
    def capture(self):
        send, receive = Endpoint.send_data, Endpoint.receive_data

        def transmit(endpoint, *args, **kwargs):
            if endpoint.side != "C":
                return (yield from send(endpoint, *args, **kwargs))
            self.save_endpoint(endpoint)
            self.send_args = args, kwargs
            for samples, label in send(endpoint, *args, **kwargs):
                if len(samples) != SYMBOL:
                    raise ValueError("expected fixed-size SHOWTIME transmit symbols")
                self.output.extend(samples)
                self.events.append((endpoint.tx_time, "tx", None))
                yield samples, label

        def receive_stream(endpoint, *args, **kwargs):
            if endpoint.side != "C":
                return (yield from receive(endpoint, *args, **kwargs))
            self.save_endpoint(endpoint)
            self.receive_args = deepcopy(args), deepcopy(kwargs)
            self.events.append((endpoint.rx_time, "prime", None))
            gen = receive(endpoint, *args, **kwargs)
            event = next(gen)
            while True:
                if event != ("read", SYMBOL):
                    raise ValueError("fixed-window replay does not model skipped or clocked samples")
                data = yield event
                self.events.append((endpoint.rx_time, "rx", array("d", data)))
                try:
                    event = gen.send(data)
                except StopIteration as stop:
                    return stop.value

        with ExitStack() as stack:
            stack.enter_context(patch.object(Endpoint, "send_data", transmit))
            stack.enter_context(patch.object(Endpoint, "receive_data", receive_stream))
            yield

    def replay(self, buffer_blocks=1, wake_guard_us=0, block_symbols=SYMBOLS_PER_BLOCK, *, duplex=False, stall_block=-1, stall_periods=0):
        if not self.events:
            raise ValueError("no exchange-side SHOWTIME samples captured")
        if any(a[0] > b[0] for a, b in zip(self.events, self.events[1:])):
            raise ValueError("capture is not in sample order")
        base = self.events[0][0]
        block_samples = block_symbols * SYMBOL
        block_ms = 1000 * block_samples / FS
        blocks = [[] for _ in range((self.events[-1][0] - base) // block_samples + 1)]
        for t, kind, pcm in self.events:
            blocks[(t - base) // block_samples].append((t, kind, pcm))
        endpoint = copy(self.endpoint)
        endpoint.trace = []
        send_args, send_kwargs = self.send_args
        receive_args, receive_kwargs = deepcopy(self.receive_args)
        tx = endpoint.send_data(*send_args, **send_kwargs)
        rx = endpoint.receive_data(*receive_args, **receive_kwargs)
        # Allocate/prefault the output before starting the virtual device.
        output = array("d", [0.0]) * len(self.output)
        count = 0
        rx_finished = False
        expected = None

        def execute(work):
            nonlocal count, expected, rx_finished
            old_count = count
            for sample, kind, pcm in work:
                if kind == "tx":
                    endpoint.tx_time = sample
                    wave, _ = next(tx)
                    output[count:count + SYMBOL] = wave if isinstance(wave, array) else array("d", wave)
                    count += SYMBOL
                else:
                    endpoint.rx_pos = endpoint.rx_time = sample
                    if kind == "prime":
                        expected = next(rx)
                        continue
                    if expected != ("read", SYMBOL):
                        raise RuntimeError("replayed RX changed its sample window")
                    try:
                        expected = rx.send(pcm)
                    except StopIteration:
                        expected = None
                        rx_finished = True

            return memoryview(output).cast("B")[old_count * 8:count * 8]

        if duplex:
            from tools.nokia.duplex import run_duplex

            stats, wakeups, completion, misses = run_duplex(
                blocks, execute, buffer_blocks=buffer_blocks, wake_guard_us=wake_guard_us,
                block_samples=block_samples, stall_block=stall_block, stall_periods=stall_periods)
            print(f"Duplex rings: {dict(stats)}", flush=True)
            expired_input = stats["rx_overflow"]
            input_metric = "dropped input blocks"
            wire_exact = stats["wire_exact"]
        else:
            expired_input, wakeups, completion, misses = pace(
                blocks, execute, buffer_blocks=buffer_blocks, wake_guard_us=wake_guard_us,
                block_samples=block_samples)
            wire_exact = True
            input_metric = "expired input blocks"
        late = len(misses)

        def p95_ms(values):
            return sorted(values)[ceil(0.95 * len(values)) - 1] / 1e6

        print(f"{len(blocks)} paced blocks at {block_ms:.3f} ms, "
              f"{buffer_blocks * block_ms:.3f} ms deadline: "
              f"{late} late, {expired_input} {input_metric}, "
              f"wake p95={p95_ms(wakeups):.3f} ms; "
              f"completion p95={p95_ms(completion):.3f} ms, "
              f"max={max(completion)/1e6:.3f} ms", flush=True)
        if misses:
            print(f"Late blocks (index, wake delay ms, work wall ms): {misses[:8]}", flush=True)
        exact = (count == len(self.output)
                 and memoryview(output).cast("B") == memoryview(self.output).cast("B"))
        print(f"Downstream PCM: {count} samples, exact={exact}", flush=True)
        return wire_exact and exact and rx_finished and not (late or expired_input), getattr(endpoint, "data", None)


def packet_ok(counts, expected):
    return (bool(counts) and counts.get("aal5_packets") == expected
            and counts.get("aal5_partial") is False
            and all(counts.get(k) == 0 for k in
                    ("aal5_errors", "crc_errors", "hec_errors", "uncorrectable")))


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("rom", type=Path)
    p.add_argument("--superframes", type=int, default=100)
    p.add_argument("--down-bytes", type=int, default=262144)
    p.add_argument("--up-bytes", type=int, default=131072)
    p.add_argument("--block-symbols", type=int, default=SYMBOLS_PER_BLOCK,
                   help="DMT symbols per virtual input/output block")
    p.add_argument("--buffer-blocks", type=int, default=1,
                   help="virtual buffer allowance per direction in blocks")
    p.add_argument("--wake-guard-us", type=int, default=0,
                   help="spin for this final interval instead of sleeping")
    p.add_argument("--duplex", action="store_true")
    p.add_argument("--stall-block", type=int, default=-1)
    p.add_argument("--stall-periods", type=int, default=0)
    args = p.parse_args()
    if args.stall_periods and not args.duplex:
        p.error("stall injection requires --duplex")
    if min(args.superframes, args.down_bytes, args.up_bytes) < 1:
        p.error("packet sizes and superframes must be positive")
    if not 1 <= args.buffer_blocks <= 8 or not 0 <= args.wake_guard_us <= 4000:
        p.error("use 1 to 8 buffer blocks and a wake guard from 0 to 4000 µs")
    if not 1 <= args.block_symbols <= SYMBOLS_PER_BLOCK:
        p.error("use between 1 and 69 symbols per block")
    down, up = make_packets(args.down_bytes, 913), make_packets(args.up_bytes, 914)
    capture = Capture()
    print(f"Capturing negotiated link (Rust={bool(dmt.native())})", flush=True)
    with capture.capture():
        result, _ = run(late_slot1(args.rom.read_bytes()), monitor=True, native_reverb=True,
                        native_rbg=True, native_rate1=True, native_rate1_timer=True,
                        native_measurement_irq=True, shared_capabilities=True,
                        native_rate_ra=True, native_rate2=True, allow_nokia_pilot=True,
                        noise=0.0002, profile=Profile(up_margin=6,
                            showtime_superframes=args.superframes, aal5_down=down, aal5_up=up))
    if (not result.link_up or not packet_ok(result.downstream, down)
            or not packet_ok(result.upstream, up)):
        raise SystemExit("capture failed payload or link checks")
    print(f"Capture passed {args.down_bytes}/{args.up_bytes} bytes at "
          f"{result.rates['down_kbps']}/{result.rates['up_kbps']} kbps", flush=True)
    ok, upstream = capture.replay(args.buffer_blocks, args.wake_guard_us, args.block_symbols,
                                  duplex=args.duplex, stall_block=args.stall_block,
                                  stall_periods=args.stall_periods)
    exact = packet_ok(upstream, up)
    print(f"Upstream AAL5: {args.up_bytes} bytes expected, exact={exact}", flush=True)
    return 0 if ok and exact else 1


if __name__ == "__main__":
    raise SystemExit(main())
