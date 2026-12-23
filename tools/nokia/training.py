"""Hybrid G.dmt Annex A training with native Nokia firmware checkpoints.

The default probe uses the native C-PILOT1 decision. Optional checkpoints
exercise pilot FEQ, R-REVERB1 mapping, native message CRC/parameter handling,
and MEDLEY readback and downstream option selection. Native dispatch
runs the modem supervisor through runtime entry. The bench clocks the
wire and supplies the modeled hardware services.
"""
from __future__ import annotations

from argparse import ArgumentParser
from collections import deque
from math import log10
from pathlib import Path
from struct import pack, unpack

from gdmt_training import N, PILOT_BIN, coefficient, reference
from .ghs import late_slot1, pcm_transaction

TRAINING_CONSTRUCTOR = 0x30C5C
START_DETECTION = 0x2074C
READ_LOGGER = 0x12C20
PILOT_DECISION = 0x20A08
PILOT_NOTIFICATION = 0x31154
LINE_POWER = 0x134F4
PILOT_INDEX_GETTER = 0x5E000  # bench vtable getter for the negotiated Annex A plan
CANCEL_TIMEOUT = 0x198A4
SUBSCRIBE_EVENT = 0x11914
INSTALL_TRANSPARENT_DEMAP = 0xD2F4
MONITOR_BUS = 0x10000000
ADC_SCALE = 32768
WINDOW = 32  # firmware requests 2**5 in its pilot logger
PILOT_COHERENCE = 0x20930   # float literal used by native dispatch
PILOT_MIN_POWER = 0x20934


def _float_word(value):
    return unpack("<I", pack("<f", value))[0]


class NativePilot:
    """Adapt the SACHEM monitor result, never its decision, from received PCM."""

    def __init__(self, native):
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE

        self.native = native
        self.boot_receiver = None
        self.windows = deque(maxlen=WINDOW)
        self.refs = reference(PILOT_BIN)
        self.detected_at = None
        self.samples_seen = 0
        self.monitor_writes = []
        self.requests = []
        self.logger_reads = []
        self.carrier = None
        vm = native.cpu
        alloc, w32 = native._alloc, native._w32
        self.detector, itf, self.monitor, channel, vtable, self.output = (
            alloc(n) for n in (0x90, 0x140, 0xB0, 0x10, 0x50, 4)
        )
        vm.mem_map(MONITOR_BUS, 0x4000)
        for address, value in (
            (self.detector + 4, itf),
            (itf + 0x68, channel),
            (channel, vtable),
            (vtable + 0x34, PILOT_INDEX_GETTER | 1),
            (itf + 0xE4, self.monitor),
            (self.monitor + 0x54, MONITOR_BUS),
            (self.monitor + 0x64, MONITOR_BUS),
        ):
            w32(address, value)
        self.training = native._call(TRAINING_CONSTRUCTOR, 0, itf)
        for address in (LINE_POWER, PILOT_INDEX_GETTER, CANCEL_TIMEOUT,
                        SUBSCRIBE_EVENT, INSTALL_TRANSPARENT_DEMAP):
            vm.hook_add(UC_HOOK_CODE, self._service, begin=address, end=address)
        vm.hook_add(UC_HOOK_MEM_WRITE, self._write, begin=MONITOR_BUS, end=MONITOR_BUS + 0xFFF)
        vm.hook_add(UC_HOOK_MEM_READ, self._read, begin=MONITOR_BUS+0x2000,
                    end=MONITOR_BUS+0x2FFF)
        native._call(START_DETECTION, self.detector, 1, self.training + 8)
        if native._r32(self.detector + 0x70) != 5:
            raise RuntimeError("unexpected firmware pilot window")
        self.arm_writes = tuple(self.monitor_writes)
        self.monitor_writes.clear()
        self.requests.clear()
        self.coherence, self.min_power = unpack("<II", vm.mem_read(PILOT_COHERENCE, 8))

    def _service(self, cpu, address, _size, _user):
        native, arm = self.native, self.native.arm
        if address == PILOT_INDEX_GETTER:
            native._return(PILOT_BIN)
        elif address == SUBSCRIBE_EVENT and cpu.reg_read(arm.UC_ARM_REG_R0):
            return  # a later checkpoint supplies the real IRQ object
        elif address == LINE_POWER:
            # No physical AGC curve: normalized PCM power in dBFS at unity.
            word = cpu.reg_read(arm.UC_ARM_REG_R1)
            power = unpack("<f", pack("<I", word))[0] / ADC_SCALE**2
            native._return(_float_word(10 * log10(power) if power > 0 else -1000))
        else:
            names = {CANCEL_TIMEOUT: "cancel pilot timeout",
                     SUBSCRIBE_EVENT: "subscribe training monitor",
                     INSTALL_TRANSPARENT_DEMAP: "install transparent demapper"}
            args = tuple(cpu.reg_read(r) for r in (arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2))
            self.requests.append((names[address], args))
            native._return()

    def _write(self, _cpu, _kind, address, size, value, _user):
        if size != 2 or address != MONITOR_BUS:
            raise RuntimeError(f"unexpected training monitor write at {address:#x}")
        self.monitor_writes.append(value)

    def _read(self, _cpu, _kind, address, size, _value, _user):
        if size != 2:
            raise RuntimeError("expected a 16-bit logger read")
        self.logger_reads.append(address - MONITOR_BUS)

    def publish_tone(self, tone, coherent, power):
        """Publish signed 24-bit sums, 40-bit power and zero status at the DSP aperture."""
        i, q = (min(0x7FFFFF, max(-0x800000, round(x))) & 0xFFFFFF
                for x in (coherent.real, coherent.imag))
        power = min((1 << 40) - 1, round(power))
        write = self.native.cpu.mem_write
        write(MONITOR_BUS + 0x2000 + 8 * tone, pack(
            "<4H", (i >> 16) | ((q >> 16) << 8), i & 0xFFFF, q & 0xFFFF, power >> 24,
        ))
        write(MONITOR_BUS + 0x2800 + 4 * tone, pack(
            "<2H", (power >> 8) & 0xFFFF, (power & 0xFF) << 8,
        ))

    def _load_logger(self, coherent, power):
        self.publish_tone(PILOT_BIN, coherent, power)
        self.logger_reads.clear()
        self.native._call(READ_LOGGER, self.detector + 8, self.monitor, PILOT_BIN)

    def push(self, samples):
        if len(samples) != N:
            raise ValueError(f"expected one {N}-sample DMT block")
        self.samples_seen += N
        self.windows.append(coefficient(samples, self.refs) * ADC_SCALE)
        if self.boot_receiver and not self.boot_receiver.pilot(samples):
            return False
        if len(self.windows) < WINDOW:
            return False
        coherent = sum(self.windows)
        power = sum(abs(z)**2 for z in self.windows) / WINDOW
        self._load_logger(coherent, power)
        detected = self.native._call(
            PILOT_DECISION, self.detector, self.output, self.coherence, self.min_power,
        )
        if not detected:
            return False
        self.carrier = self.native._r32(self.output)
        self.native._call(PILOT_NOTIFICATION, self.training, detected, self.carrier, WINDOW)
        if not self.monitor_writes:
            raise RuntimeError("firmware detected pilot but never armed the training monitor")
        self.detected_at = self.samples_seen
        return True


def run(image, *, gain=-0.7, reverse_gain=0.8, noise=0.002, delay=387, reverse_delay=511,
        monitor=False, native_timers=False, native_dispatch=False, native_reverb=False,
        native_messages=False, native_medley=False, native_bigi=False, native_bits_gains=False,
        native_final=False, native_rbg=False, allow_nokia_pilot=False, native_rate2=False,
        native_rate_ra=False, native_rate1=False, shared_capabilities=False, mask_upstream=True,
        central_request_detector=None, rms_pilot=False, handshake=None, native_indicators=False,
        statistics_period_ms=1000, remote_tones_detector=None, **options):
    """Run G.hs and selected native training checkpoints against the bench."""
    import gdmt_init
    from performance import SUPERFRAME_MS

    if (not isinstance(statistics_period_ms, int) or statistics_period_ms <= 0 or
            (statistics_period_ms not in (500, 1000) and statistics_period_ms % SUPERFRAME_MS)):
        raise ValueError("M1122 statistics period must be 500 ms, 1000 ms or whole superframes")
    if native_indicators and not native_dispatch:
        raise ValueError("M1122 indicator reporting requires native dispatch")
    if native_dispatch:
        native_timers = native_reverb = native_rate1 = native_rate_ra = native_rate2 = True
        native_rbg = shared_capabilities = True
    if rms_pilot and (not native_rbg or allow_nokia_pilot or options.get("down_pilot_tolerance_db")):
        raise ValueError("RMS pilot correction requires native R-B&G and strict validation")
    if allow_nokia_pilot and not native_rbg:
        raise ValueError("Nokia pilot compatibility is only for unmodified native R-B&G")
    native_final |= native_rbg
    if handshake is not None and remote_tones_detector is not None:
        raise ValueError("startup detection requires a live handshake")
    if handshake is None:
        handshake = pcm_transaction(image, gain=gain, reverse_gain=reverse_gain,
                                    central_request_detector=central_request_detector,
                                    remote_tones_detector=remote_tones_detector,
                                    noise=noise, delay_samples=delay, reverse_delay=reverse_delay)
    if native_timers:
        from .training_timers import TimedPilot

        detector_class = TimedPilot
    elif monitor:
        from .training_monitor import NativePilotMonitor

        detector_class = NativePilotMonitor
    else:
        detector_class = NativePilot
    from .ghs import BootTransaction, NativeHandshake
    transaction = handshake[0].negotiation
    if native_dispatch and isinstance(transaction, BootTransaction):
        from .training_boot import BootPilot

        detector = BootPilot(handshake, rms_pilot, native_indicators, statistics_period_ms)
        if mask_upstream:
            options["upstream_mask"] = detector.final_messages.plan
        if allow_nokia_pilot:
            options["down_pilot_tolerance_db"] = 1.0
        result = gdmt_init.run(delay_samples=delay, reverse_delay=reverse_delay,
                               gain=gain, reverse_gain=reverse_gain, noise=noise, ghs=handshake,
                               remote_pilot_factory=lambda: detector, max_restarts=0, **options)
        return result, detector
    native = NativeHandshake(image) if isinstance(transaction, BootTransaction) else transaction.native
    detector = detector_class(native)
    if isinstance(transaction, BootTransaction):
        detector.boot_receiver = transaction.receiver
    detector.handshake = handshake   # (remote, central) G.hs session, for audits.
    if native_dispatch:
        from .training_acquisition import ReverbAcquisition

        detector.acquisition = ReverbAcquisition(detector)
    if native_reverb:
        from .training_reverb import build_reverb

        detector.reverb = build_reverb(detector.native)
        options["remote_first_reverb"] = detector.reverb.samples
    native_bits_gains |= native_final
    if shared_capabilities and not (native_rate1 and native_bits_gains):
        raise ValueError("shared capabilities require native R-MSG1 and bits-and-gains")
    native_bigi |= native_bits_gains or native_rate2 or native_rate_ra
    native_medley |= native_bigi
    if native_messages or native_medley or native_rate1:
        from .training_messages import NativeMessages1

        detector.messages = NativeMessages1(detector.native, shared_capabilities=shared_capabilities)
        if native_dispatch:
            from .training_timer import RateExchange
            detector.messages.dispatcher = detector
            detector.exchange = RateExchange(detector, detector.native._r32(detector.messages.message + 4))
            from .training_showtime import Supervisor
            detector.native_indicators = native_indicators
            detector.statistics_period_ms = statistics_period_ms
            detector.supervisor = Supervisor(detector.exchange)
            from .training_sachem import TrainingSachem
            detector.sachem = TrainingSachem(detector)
        options["remote_c_messages1"] = detector.messages.receive
    if native_rate1:
        from .training_reply import capture_rate1

        detector.rate1_replies = []

        def rate1_reply():
            result = capture_rate1(detector.messages)
            detector.rate1_replies.append(result)
            return result[0]

        options["remote_rate1_reply"] = rate1_reply
    if native_medley:
        from .training_medley import NativeMedley

        detector.medley = NativeMedley(detector.messages, annex_a=native_bigi)
        options.update(remote_medley_readout=detector.medley.measure,
                       remote_c_adaptive=detector.medley.receive_adaptive,
                       remote_rate_selector=detector.medley.choose)
    if native_bigi:
        from .training_bigi import NativeCapacity

        detector.bigi = NativeCapacity(detector.messages, capture_rbg=native_final, rms_pilot=rms_pilot)
        options["remote_down_capacity"] = detector.bigi
        if native_bits_gains:
            options["remote_down_allocate"] = detector.bigi.fit
    if native_final:
        from .training_final import NativeFinalMessages

        detector.final_messages = NativeFinalMessages(detector.messages)
        if native_dispatch:
            # The firmware's TX channel covers fewer carriers than it trains;
            # mask_upstream=False lets the peer load the rest (an audit probe).
            plan = detector.final_messages.upstream_plan()
            if mask_upstream:
                options["upstream_mask"] = plan
        options["remote_c_final"] = detector.final_messages.receive
    if native_rbg:
        options["remote_down_reply"] = detector.bigi.wire_reply
        if allow_nokia_pilot:
            options["down_pilot_tolerance_db"] = 1.0
    if native_rate_ra:
        from .training_reply import capture_rate_ra

        detector.rate_ra_replies = []

        def rate_ra_reply(margin, option, attenuation):
            chosen = detector.medley.selections[-1]
            if chosen.exchange != "first" or option != chosen.option:
                raise RuntimeError("native R-RATES-RA called before the first selection")
            result = capture_rate_ra(detector.bigi.probes[margin], option, attenuation)
            detector.rate_ra_replies.append(result)
            return result[0]

        options["remote_rate_ra_reply"] = rate_ra_reply
    if native_rate2:
        from .training_reply import capture_rate2

        detector.rate2_replies = []

        def rate2_reply(margin, option, attenuation):
            chosen = detector.medley.selections[-1]
            if chosen.exchange != "adaptive" or option != chosen.option:
                raise RuntimeError("native R-RATES2 called before adaptive selection")
            result = capture_rate2(detector.bigi.probes[margin], option, chosen.required_bits, attenuation)
            detector.rate2_replies.append(result)
            return result

        options["remote_rate2_reply"] = rate2_reply
    result = gdmt_init.run(delay_samples=delay, reverse_delay=reverse_delay,
                           gain=gain, reverse_gain=reverse_gain, noise=noise, ghs=handshake,
                           remote_pilot_factory=lambda: detector, max_restarts=0, **options)
    return result, detector


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("rom", type=Path, help="Gx1x2230 ZIMG (R02-R04)")
    parser.add_argument("--native-dispatch", action="store_true",
                        help="run native training events through firmware SHOWTIME entry")
    parser.add_argument("--native-timers", action="store_true",
                        help="run the pilot monitor and gate R-REVERB1 on guest timer events")
    parser.add_argument("--monitor", action="store_true", help="run the next native monitor event before handoff")
    parser.add_argument("--native-reverb", action="store_true", help="render R-REVERB1 from the firmware mapper")
    parser.add_argument("--native-messages", action="store_true", help="check the first training message CRCs in firmware")
    parser.add_argument("--native-medley", action="store_true", help="run the native MEDLEY readout and rate choices")
    parser.add_argument("--native-bigi", action="store_true", help="use firmware bit budget during rate exchange")
    parser.add_argument("--native-bits-gains", action="store_true", help="also use the native B&G allocator")
    parser.add_argument("--native-final", action="store_true", help="also decode and validate C-MSG2/C-RATES2/C-B&G in firmware")
    parser.add_argument("--native-rbg", action="store_true", help="transmit the original firmware R-B&G and CRC")
    parser.add_argument("--allow-nokia-pilot", action="store_true", help="lab-only: accept a pilot within 1 dB of RMS")
    parser.add_argument("--native-rate2", action="store_true", help="transmit native R-MSG2/R-RATES2 and both CRCs")
    parser.add_argument("--native-rate-ra", action="store_true", help="transmit native R-MSG-RA/R-RATES-RA and both CRCs")
    parser.add_argument("--native-rate1", action="store_true", help="transmit native R-RATES1/R-MSG1 and both CRCs")
    parser.add_argument("--shared-capabilities", action="store_true", help="share the native capability container across training")
    parser.add_argument("--rms-pilot", action="store_true",
                        help="correct the sender's pilot gain before firmware R-CRC5 generation")
    parser.add_argument("--native-indicators", action="store_true",
                        help="use firmware showtime indicators and EOC CRC commands")
    parser.add_argument("--host-boot", type=Path, help="run the PPC wrapper and application with Bxxxx110.R01")
    parser.add_argument("--board-config", type=int, choices=range(4), help="simulated boot provisioning word")
    parser.add_argument("--host-upload", action="store_true",
                        help="gate C-TONES on the uploaded R04 guest arming its RX queue")
    parser.add_argument("--d50-activation", action="store_true",
                        help="use the D50 tone model to trigger G.hs C-TONES")
    args = parser.parse_args()
    if args.native_indicators and not args.native_dispatch:
        parser.error("--native-indicators requires --native-dispatch")
    if args.rms_pilot and (args.allow_nokia_pilot or not (args.native_dispatch or args.native_rbg)):
        parser.error("--rms-pilot requires --native-dispatch or --native-rbg without --allow-nokia-pilot")
    request_detector = None
    if args.d50_activation:
        from tools.nokia_d50.m1122 import Monitor
        request_detector = Monitor().detect_request
    if args.native_dispatch:
        args.native_timers = args.native_reverb = args.native_rbg = True
        args.native_rate1 = args.native_rate_ra = args.native_rate2 = True
    raw = args.rom.read_bytes()
    receiver = None
    if (args.host_boot is None) != (args.board_config is None):
        parser.error("--host-boot and --board-config must be supplied together")
    if args.host_upload or args.host_boot:
        from .host_upload import trace_upload
        from .modem import Modem
        from .modem_dsp import StartupReceiver

        if args.host_boot:
            from .wrapper import boot_wrapper
            host = boot_wrapper(raw, board_selector=0x21, boot=args.host_boot.read_bytes(),
                                board_config=args.board_config).host
            print(host)
            upload = host.upload
            if upload.slot != 1:
                parser.error("training requires slot 1")
        else:
            upload = trace_upload(raw, strap=0x100, variant=0)
        print(f"Boot diagnostic {upload.diagnostic.status:#x}, modeled ROM acknowledgment 0x80")
        image = upload.modem
        receiver = StartupReceiver(host.modem if args.host_boot else Modem(image, mailbox=upload.mailbox))
    else:
        image = late_slot1(raw)
    # The booted ARM holds user traffic for 50 ms (almost three superframes).
    options = {}
    if receiver and args.native_dispatch:
        from gdmt_init import Profile
        options["profile"] = Profile(showtime_superframes=6)
    result, pilot = run(image, native_dispatch=args.native_dispatch, remote_tones_detector=receiver, **options,
                        monitor=args.monitor, native_timers=args.native_timers,
                        native_reverb=args.native_reverb, native_messages=args.native_messages,
                        native_medley=args.native_medley, native_bigi=args.native_bigi, native_bits_gains=args.native_bits_gains, native_final=args.native_final, native_rbg=args.native_rbg,
                        allow_nokia_pilot=args.allow_nokia_pilot, native_rate2=args.native_rate2,
                        native_rate_ra=args.native_rate_ra, native_rate1=args.native_rate1,
                        shared_capabilities=args.shared_capabilities, native_indicators=args.native_indicators,
                        central_request_detector=request_detector, rms_pilot=args.rms_pilot)
    if receiver is not None:
        print(f"Booted guest closed DPLL at tick {receiver.closed_at}, armed RX at {receiver.rx_at}, "
              f"detected C-GALF at {receiver.galf_at} and C-FLAG at {receiver.flag_at}, "
              f"queued CLR at {receiver.clr_at}")
        print(f"Booted guest TX completions {receiver.completions}, C-PILOT1 at {receiver.pilot_at}")
        if receiver.tx_done_at is not None:
            print(f"Booted ARM TX completion at tick {receiver.tx_done_at}, "
                  f"showtime at {receiver.showtime_at}, state {receiver.state}")
    if receiver and receiver.modem.host_link:
        link = receiver.modem.host_link
        print(f"PPC issued {len(link.commands)} runtime commands, consumed {len(link.replies)} replies "
              f"with status bytes {sorted(set(map(hex, link.replies)))}")
    if receiver and args.native_dispatch:
        rx = [(name, sum(batches)) for name, batches in pilot.sachem.rx.transfers]
        print(f"Booted ARM FIFO drains {pilot.sachem.drains}, RX words {rx}")
        if receiver.reply:
            print(f"R-B&G pilot gain {receiver.reply.pilot_gain}, original {receiver.reply.original_pilot_gain}")
        print(f"ARM rate reports {[header for _, header in pilot.rate_ra_replies + pilot.rate2_replies]}")
        print(f"Simulated link {result.central} / {result.remote}, {result.rates}")
        return
    if args.d50_activation:
        print("D50-triggered central startup", pilot.handshake[1].startup.trace)
    print(f"Nokia native C-PILOT1: bin {pilot.carrier} after {pilot.detected_at} samples")
    if not args.native_dispatch:
        print(f"Native monitor writes: {[hex(word) for word in pilot.monitor_writes]}")
    if args.native_dispatch:
        events = [event for event in pilot.dispatched if event != "C-REVERB1"]
        print(f"Native REVERB windows: {pilot.dispatched.count('C-REVERB1')}")
        print(f"Dispatched events: {' -> '.join(events)}")
        device = pilot.sachem
        print(f"SACHEM mapper uploads: {len(pilot.reverb.uploads)}, TX stages: {device.tx.stages}")
        print(f"SACHEM FIFO drains (symbols): {device.drains}")
        print(f"SACHEM logger start/stop (TX symbols): {device.logger_started}/{device.logger_stopped}")
        supervisor = pilot.supervisor
        for side, words in supervisor.maps.items():
            print(f"SACHEM runtime {side.upper()}: {len(words)} map words, "
                  f"{len(supervisor.programs[side])} program words")
        if supervisor.gains.values:
            print(f"SACHEM TX gains: {sum(bool(g) for g in supervisor.gains.values)} active "
                  f"of {len(supervisor.gains.values)} coefficients")
        if device.online:
            for side, path in (("RX", device.downstream), ("TX", device.upstream)):
                buffer = path.framing.interleaved
                print(f"SACHEM {side} framing: {path.frames} frames, RS parity {buffer.parity}, "
                      f"depth {buffer.depth}, trellis {path.coded}")
        print(f"Native modem state: {supervisor.state}")
    if args.native_timers:
        print(f"Pilot timer expiries (ticks, callback): {pilot.expiries}")
    if args.monitor or args.native_timers:
        print(f"Native FEQ gain: {pilot.feq_gain:.6g}; words {pilot.feq_words.hex()}; timer {pilot.timer_request}")
    if args.native_reverb:
        print(f"Native R-REVERB1: {len(pilot.reverb.bins)} active tones, {len(pilot.reverb.schedule)} uploaded words")
    bigi = args.native_bigi or args.native_bits_gains or args.native_final or args.native_rbg
    bigi = bigi or args.native_rate2 or args.native_rate_ra
    if args.native_messages or args.native_medley or args.native_rate1 or bigi:
        print(f"Native C-MESSAGES1 accepted: {[c.accepted for c in pilot.messages.checks]}")
        for check in pilot.messages.checks:
            if check.parameters:
                p = check.parameters
                print(f"Native parameters: {p.max_bits} bits/tone, {p.psd_dbm_hz} dBm/Hz, "
                      f"{p.target_margin} dB target margin, framing {p.framing}")
    if args.native_medley or bigi:
        print(f"Native MEDLEY: {pilot.medley.symbols} symbols, choices {pilot.medley.selections}")
    if bigi:
        for margin, result_bigi in pilot.bigi.results.items():
            print(f"Native Bigi at {margin} dB margin: {result_bigi.supported_bits} gross bits, "
                  f"{sum(b != 0 for b in result_bigi.budget_bits)} loaded tones")
    if args.native_final or args.native_rbg:
        print(f"Native final training outcomes: {[c.outcome for c in pilot.final_messages.checks]}")
        for probe in pilot.bigi.probes.values():
            if probe.reply:
                if args.rms_pilot:
                    print(f"Sender pilot before correction: {probe.reply.original_pilot_gain}")
                print(f"R-B&G: pilot gain {probe.reply.pilot_gain}, "
                      f"RMS data gain {probe.reply.rms_gain}; data tones match: {probe.reply.data_tones_match}")
    if args.native_rate1:
        print(f"Native R-MSG1: {[header for _, header in pilot.rate1_replies]}")
    if args.native_rate_ra:
        print(f"Native R-MSG-RA: {[header for _, header in pilot.rate_ra_replies]}")
    if args.native_rate2:
        print(f"Native R-MSG2: {[header for _, header in pilot.rate2_replies]}")
    print(f"Hybrid bench: {result.central} / {result.remote}; {result.rates}")


if __name__ == "__main__":
    main()
