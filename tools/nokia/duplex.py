"""Two bounded clocked queues between a virtual DSL converter and DSP worker."""
from collections import Counter
from hashlib import sha256
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic_ns, sleep, thread_time_ns

from gdmt_training import FS


def run_duplex(blocks, execute, *, buffer_blocks, block_samples, wake_guard_us=0,
               stall_block=-1, stall_periods=0):
    """Clock input and output in a separate thread; reject gaps, not just lateness.

    The device always advances one sequence at each absolute release, including
    when a queue loses data. DSP state is never replayed across an input gap.
    """
    if not 1 <= buffer_blocks <= 8 or block_samples <= 0 or not blocks:
        raise ValueError("need blocks and a capacity from one to eight")
    if stall_periods < 0 or (stall_periods and not 0 <= stall_block < len(blocks)):
        raise ValueError("invalid injected stall")
    rx, tx = Queue(buffer_blocks), Queue(buffer_blocks)
    device, worker = Counter(), Counter()
    wakeups, completion, misses = [], [], []
    generated, consumed = sha256(), sha256()
    done = Event()
    errors = []
    numerator = block_samples * 10**9
    start = monotonic_ns() + 3 * numerator // FS

    def at(index):
        return start + index * numerator // FS

    def clock_device():
        pending = None
        try:
            for tick in range(len(blocks) + buffer_blocks):
                target = at(tick)
                slack = target - monotonic_ns() - wake_guard_us * 1000
                if slack > 0:
                    sleep(slack / 10**9)
                while monotonic_ns() < target:
                    pass
                device["wake_max_ns"] = max(device["wake_max_ns"], monotonic_ns() - target)
                wanted = tick - buffer_blocks
                if wanted >= 0:
                    while True:
                        if pending is None:
                            try:
                                pending = tx.get_nowait()
                            except Empty:
                                break
                        seq, pcm = pending
                        if seq >= wanted:
                            break
                        device["tx_stale"] += 1
                        pending = None
                    if pending is None or pending[0] != wanted:
                        device["tx_underrun"] += 1
                    else:
                        consumed.update(pending[1])
                        device["played"] += 1
                        pending = None
                if tick < len(blocks):
                    try:
                        rx.put_nowait((tick, blocks[tick]))
                    except Full:
                        device["rx_overflow"] += 1
            # Account for results arriving after the last sink deadline.
            if pending is not None:
                device["tx_stale"] += 1
        except Exception as exc:
            errors.append(exc)
        finally:
            done.set()

    def dsp_worker():
        expected = 0
        while True:
            if done.is_set() and rx.empty():
                return
            try:
                seq, work = rx.get(timeout=0.02)
            except Empty:
                continue
            if seq != expected:
                worker["rx_gap"] += seq - expected
                return
            expected += 1
            began = monotonic_ns()
            cpu0 = thread_time_ns()
            if seq == stall_block and stall_periods:
                sleep(stall_periods * numerator / FS / 10**9)
            try:
                pcm = execute(work)
            except Exception as exc:
                errors.append(exc)
                return
            finished = monotonic_ns()
            cpu = thread_time_ns() - cpu0
            worker["work_cpu_max_ns"] = max(worker["work_cpu_max_ns"], cpu)
            worker["work_wall_max_ns"] = max(worker["work_wall_max_ns"], finished - began)
            wakeups.append(began - at(seq))
            completion.append(finished - at(seq))
            if finished > at(seq + buffer_blocks):
                misses.append((seq, (began - at(seq)) / 1e6, (finished - began) / 1e6))
                worker["late_result"] += 1
                continue
            generated.update(pcm)
            try:
                tx.put_nowait((seq, pcm))
                worker["produced"] += 1
            except Full:
                worker["tx_overflow"] += 1

    worker_thread = Thread(target=dsp_worker)
    device_thread = Thread(target=clock_device)
    worker_thread.start()
    device_thread.start()
    device_thread.join()
    worker_thread.join()
    if errors:
        raise errors[0]
    device["tx_stale"] += tx.qsize()
    for metric in ("rx_overflow", "tx_underrun", "tx_stale", "played"):
        device.setdefault(metric, 0)
    for metric in ("rx_gap", "late_result", "tx_overflow", "produced"):
        worker.setdefault(metric, 0)
    stats = {**device, **worker}
    stats["wire_exact"] = (stats["played"] == len(blocks)
                           and consumed.digest() == generated.digest())
    return stats, wakeups, completion, misses
