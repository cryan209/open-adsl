"""Transfer files through a reusable, sampled ADSL2/ADSL2+ SHOWTIME session."""
import argparse
import math
from pathlib import Path
import struct

import adsl2_init as init
import adsl2_olr as olr
import adsl2plus_link as link
import phy
from tools import adsl_handshake, nz_adsl, radsl_flow as flow

PROFILES = {'2': phy.G992_3_A, '2+': phy.G992_5_A,
            'L1': phy.G992_3_L1, 'L2': phy.G992_3_L2}
FRAME = struct.Struct('!II')  # Bench file offset and total, within AAL5.
CHUNK = 1500-FRAME.size


def segments(data):
    if len(data) > 0xffffffff:
        raise ValueError('file exceeds 32-bit offset field')
    return [FRAME.pack(i, len(data))+data[i:i+CHUNK] for i in range(0, max(1, len(data)), CHUNK)]


def assemble(pdus):
    file = bytearray()
    total = None
    for pdu in pdus:
        if len(pdu) < FRAME.size:
            raise init.InitError('short file header')
        pos, size = FRAME.unpack_from(pdu)
        if (pos != len(file) or (total is not None and (size != total or pos >= total)) or
                len(pdu)-FRAME.size != min(CHUNK, size-pos)):
            raise init.InitError('file gap, duplicate or invalid length')
        total = size
        file.extend(pdu[FRAME.size:])
    if len(file) != total:
        raise init.InitError('incomplete file')
    return bytes(file)


class AckTimeout(init.InitError):
    pass


class Sender:
    """One ATU's selective-repeat service above AAL5, clocked in data symbols."""
    def __init__(self, modem, tag, direction, data, period):
        self.modem, self.tag, self.period = modem, tag, period
        self.flow = flow.Endpoint(direction, data)
        self.ack = False

    def poll(self):
        e, f = self.modem, self.flow
        for pdu in e.showtime_packets:
            if pdu.startswith(self.tag):
                frame = pdu[len(self.tag):]
                if f.accept(frame) and flow.HEADER.unpack_from(frame)[2] != flow.IDLE:
                    self.ack = True  # Including duplicates after a lost ACK.
        e.showtime_packets.clear()
        if e.source.queue:
            return  # Pace to the local cell source, not to the peer's progress.
        tick = e.tx_data//self.period
        if f.exhausted(tick, 4):
            raise AckTimeout('AAL5 acknowledgement timeout')
        if f.done and not self.ack:
            return
        frame, = f.launch(tick, 1)
        if self.ack or flow.HEADER.unpack_from(frame)[2] != flow.IDLE:
            e.submit([self.tag+frame])
            self.ack = False


class Session:
    """One initialization; keep transmitting idle cells between file batches."""
    def __init__(self, mode='2+', *, metres=1500, gauge=26, noise=-125, margin=6,
                 trellis=True, vci=35, seed=1, reliable=False, retrain=False,
                 bitswap=False, sra=False, auto_sra=None, clock_ppm=0., clock_recovery=True,
                 loop_timing=False, ghs=False):
        self.automatic = mode == 'auto'
        if self.automatic:
            mode = adsl_handshake.Automatic.order[0]
            ghs = True
        if mode not in PROFILES or not 32 <= vci <= 65535:
            raise ValueError('expected an ADSL2-family mode and VCI 32..65535')
        if metres < 0 or not all(map(math.isfinite, (metres, noise, margin))):
            raise ValueError('expected a nonnegative length and finite levels')
        profile = PROFILES[mode]
        if ghs and (sra or auto_sra is not None):
            raise ValueError('fixed G.hs ATM profile does not negotiate SRA')
        self.mode = mode
        self.handshake = None
        if ghs:
            trellis = False  # Use the fixed-profile uncoded PARAMS policy.

        def config(direction):
            levels = nz_adsl.spectrum(mode, direction) if ghs or mode.startswith('L') else None
            return init.Config(margin_db=margin, up_margin_db=margin, trellis=trellis,
                               depth=8 if direction == 'down' else 16, vci=vci,
                               tx_psd=levels, one_bit=not trellis, bitswap=bitswap, sra=sra,
                               auto_sra=auto_sra, clock_recovery=clock_recovery, loop_timing=loop_timing)

        central, remote = config('down'), config('up')
        lines = init.open_lines(central, remote, profile, metres, gauge, noise,
                                1500*profile.size//1024, None, seed, clock_ppm)
        if self.automatic:
            self.handshake = adsl_handshake.Automatic()
            self.call = self.handshake.connect(central, remote, *lines)
        else:
            if ghs:
                self.handshake = adsl_handshake.Handshake(mode)
            self.call = init.activate(central, remote, *lines, 1, 30000, self.handshake)
        self.reliable = reliable or retrain
        self.retrain = retrain
        self.batch = self.repeats = self.duplicates = self.retrains = 0
        self.failed = False
        self._rates()

    def _rates(self):
        c, r = self.call.central, self.call.remote
        if not self.call.showtime or c.report is None or r.report is None:
            raise init.InitError(f'no two-way SHOWTIME: {c.state}, {r.state}')
        if self.handshake:
            self.mode, = self.handshake.selected.modes
        self.framing = r.olr.rx.framing, c.olr.rx.framing
        self.rates = tuple(float(f.paths[0].net_rate())/1000 for f in self.framing)
        self.period = 32+sum(link.framed_symbols(f, [bytes(1504)]*2) for f in self.framing)
        if r.olr.auto or c.olr.auto:
            self.period *= 2  # Allow a fall to half the startup rate during a batch.

    def request_rate(self, direction, delta):
        """Queue a signed change in bits/data symbol; traffic need not stop."""
        if direction not in ('down', 'up') or not isinstance(delta, int) or not delta:
            raise ValueError('expected direction down/up and a nonzero integer bit change')
        rx = self.call.remote if direction == 'down' else self.call.central
        if not rx.olr.sra:
            raise ValueError('SRA not enabled')
        changes = olr.select(rx.olr.rx, rx.olr.snr or rx.snr, delta)
        rx.olr.request(changes)

    def idle(self, symbols):
        """Keep both transmitters running for at least this many data symbols."""
        c, r = self.call.central, self.call.remote
        targets = c.rx_data+symbols, r.rx_data+symbols
        while c.rx_data < targets[0] or r.rx_data < targets[1]:
            self.call.step()
        self._rates()

    def transfer(self, down, up=b''):
        if self.failed:
            raise init.InitError('reconnect after an incomplete transfer')
        c, r = self.call.central, self.call.remote
        if self.reliable:
            result = self._reliable(down, up)
            self._rates()
            return result
        ds, us = segments(down), segments(up)
        # Bound the wait even when AAL5 silently drops the last PDU. Allow
        # extra sync symbols, opposite-direction steps and residual pipeline.
        count = max(link.framed_symbols(f, data) for f, data in zip(self.framing, (ds, us)))
        if r.olr.auto or c.olr.auto:
            count *= 2
        limit = self.call.symbols+2*(count+count//68+128)
        self.failed = True
        c.submit(ds)
        r.submit(us)
        while len(r.showtime_packets) < len(ds) or len(c.showtime_packets) < len(us):
            if self.call.symbols >= limit:
                raise init.InitError('AAL5 delivery timed out')
            self.call.step()
        result = assemble(r.showtime_packets), assemble(c.showtime_packets)
        if result != (down, up):
            raise init.InitError('file verification failed')
        c.showtime_packets.clear()
        r.showtime_packets.clear()
        self._rates()
        self.failed = False
        return result

    def _reliable(self, down, up):
        # A late ACK from an earlier batch must not retire new data. One
        # timer tick covers both pipelines plus a queued reverse data PDU.
        self.batch += 1
        tag = struct.pack('!I', self.batch)
        c = Sender(self.call.central, tag, b'D', down, self.period)
        r = Sender(self.call.remote, tag, b'U', up, self.period)
        self.failed = True
        remaining = self.retrain
        while True:
            lost = max(c.modem.sync_run_missed, r.modem.sync_run_missed) >= 3
            try:
                c.poll()
                r.poll()
            except AckTimeout:
                if not remaining:
                    raise
                lost = True
            if lost and remaining:
                remaining = False
                self.retrains += 1
                if self.automatic:
                    co, rt = self.call.central, self.call.remote
                    self.call = self.handshake.connect(co.config, rt.config, co.line_out, rt.line_out)
                else:
                    self.call = self.call.retrain()
                self._rates()
                for sender, modem in ((c, self.call.central), (r, self.call.remote)):
                    sender.modem, sender.period = modem, self.period
                    sender.flow.retrained()
                continue
            if c.flow.done and r.flow.done:
                break
            for _ in range(8):
                self.call.step()
        self.repeats = c.flow.repeats+r.flow.repeats
        self.duplicates = c.flow.duplicates+r.flow.duplicates
        result = bytes(r.flow.received), bytes(c.flow.received)
        if result != (down, up):
            raise init.InitError('file verification failed')
        self.failed = False
        return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode', choices=(*PROFILES, 'auto'), default='2+',
                   help='auto: negotiate 2+, 2, L2 then L1 until two-way SHOWTIME')
    p.add_argument('--ghs', action='store_true', help='negotiate the fixed ATM profile over A43 (uncoded)')
    p.add_argument('--metres', '--loop', type=float, default=1500)
    p.add_argument('--gauge', type=int, choices=(24, 26), default=26)
    p.add_argument('--noise', type=float, default=-125)
    p.add_argument('--margin', type=float, default=6)
    p.add_argument('--no-trellis', action='store_true')
    p.add_argument('--clock-ppm', type=float, default=0., help='remote clock offset from discovery, ±100 ppm')
    p.add_argument('--no-clock-recovery', action='store_true', help='leave the ADC clocks uncorrected')
    p.add_argument('--loop-timing', action='store_true', help='steer the upstream DAC from downstream timing')
    p.add_argument('--vci', type=int, default=35)
    p.add_argument('--reliable', action='store_true', help='selective repeat over AAL5')
    p.add_argument('--slip', type=int, default=0, help='insert (+) or delete (-) downstream PCM samples')
    p.add_argument('--retrain', action='store_true', help='allow one cold retrain per reliable transfer')
    p.add_argument('--loss-db', type=float, default=0, help='extra downstream loss after training')
    p.add_argument('--bitswap', action='store_true', help='receiver-directed bit swaps in SHOWTIME')
    p.add_argument('--tone-noise', nargs=2, type=float, metavar=('TONE', 'DB'),
                   help='extra downstream tone noise, dB relative to white noise')
    p.add_argument('--auto-sra', action='store_true', help='adapt the rate to persistent noise margins')
    p.add_argument('--noise-rise', nargs=2, type=float, metavar=('DB', 'SYMBOLS'),
                   help='raise downstream white noise for this many line symbols after training')
    p.add_argument('--up-noise-rise', nargs=2, type=float, metavar=('DB', 'SYMBOLS'),
                   help='same as --noise-rise for the upstream')
    p.add_argument('--sra-down', type=int, default=0, help='signed downstream bits/symbol change')
    p.add_argument('--sra-up', type=int, default=0, help='signed upstream bits/symbol change')
    p.add_argument('--input', type=Path)
    p.add_argument('--upload', type=Path)
    p.add_argument('--output', type=Path)
    p.add_argument('--received-up', type=Path)
    args = p.parse_args(argv)
    if args.loop_timing and (not args.clock_ppm or args.no_clock_recovery):
        p.error('loop timing needs a nonzero --clock-ppm and clock recovery')
    if args.auto_sra and (args.sra_down or args.sra_up):
        p.error('choose automatic or manual SRA')
    try:
        paths = [path for path in (args.input, args.upload) if path]
        for dest in (args.output, args.received_up):
            if dest is None:
                continue
            if any(dest.resolve() == src.resolve() or
                   (dest.exists() and src.exists() and dest.samefile(src)) for src in paths):
                p.error('choose distinct output paths separate from the inputs')
            paths.append(dest)
        down = args.input.read_bytes() if args.input else bytes(range(256))*64
        up = args.upload.read_bytes() if args.upload else b'ADSL upload\0'*512
        session = Session(args.mode, metres=args.metres, gauge=args.gauge, noise=args.noise,
                          margin=args.margin, trellis=not args.no_trellis, vci=args.vci,
                          reliable=args.reliable, retrain=args.retrain, bitswap=args.bitswap,
                          sra=bool(args.sra_down or args.sra_up),
                          auto_sra=olr.Policy() if args.auto_sra else None,
                          clock_ppm=args.clock_ppm, clock_recovery=not args.no_clock_recovery,
                          loop_timing=args.loop_timing, ghs=args.ghs)
        if session.automatic:
            initial_attempts = len(session.handshake.attempts)
            for mode, outcome in session.handshake.attempts:
                print(f'Activation {mode}: {outcome}')
        if session.handshake:
            h = session.handshake
            print(f'G.hs A43: {len(h.frames)} segments, {h.seconds:.3f} s, selected {h.selected.modes[0]}, '
                  f'uncoded ATM, down/up clock corrections {h.rates[0]*1e6:+.2f}/{h.rates[1]*1e6:+.2f} ppm')
        c, r = session.call.central, session.call.remote
        print(f'{PROFILES[session.mode].name} SHOWTIME 0/{args.vci}, pilot {r.pilot}, '
              f'net {session.rates[0]:.1f}/{session.rates[1]:.1f} kbit/s')
        if not math.isfinite(args.loss_db) or args.loss_db < 0:
            p.error('expected finite nonnegative loss')
        if args.loss_db:
            for k in r.line_in.gain:
                r.line_in.gain[k] *= 10**(-args.loss_db/20)
        for receiver, rise in ((r, args.noise_rise), (c, args.up_noise_rise)):
            if rise:
                db, duration = rise
                if not duration.is_integer():
                    p.error('noise duration must be a whole number of line symbols')
                receiver.line_in.raise_noise(db, int(duration))
        if args.tone_noise:
            tone, level = args.tone_noise
            if tone not in r.line_in.gain or not -100 <= level <= 100:
                p.error('expected downstream tone and noise level within ±100 dB')
            r.line_in.tone_noise[int(tone)] = level
        for direction, delta in (('down', args.sra_down), ('up', args.sra_up)):
            if delta:
                session.request_rate(direction, delta)
        if args.slip:
            r.line_in.schedule_slip(16*r.profile.symbol+123, args.slip)
        received, uploaded = session.transfer(down, up)
        c, r = session.call.central, session.call.remote
        if args.bitswap or args.sra_down or args.sra_up or args.auto_sra:
            # A small file can finish before the reverse overhead message.
            for _ in range(48):
                if not any(e.olr.pending or e.olr.rx_next for e in (c, r)):
                    break
                session.idle(68)
            print(f'Current net {session.rates[0]:.1f}/{session.rates[1]:.1f} kbit/s')
            for e, key in ((r, 'down_params'), (c, 'up_params')):
                for index, rate in e.olr.rate_changes:
                    print(f'{e.rx_dir} data index {index}: {rate:.1f} kbit/s')
                changes = [f'{k}:{a.bits}->{b.bits}' for k, (a, b) in enumerate(
                    zip(e.far[key][0].table, e.olr.rx.table), 1) if a.bits != b.bits]
                print(f'{e.rx_dir} OLR at data indices {e.olr.rx_changes}, '
                      f'pending {bool(e.olr.pending or e.olr.rx_next)}, '
                      f'rejected {e.olr.rejected}, timeouts {e.olr.timeouts}: '+', '.join(changes))
        if session.retrains:
            if session.automatic:
                for mode, outcome in session.handshake.attempts[initial_attempts:]:
                    print(f'Reactivation {mode}: {outcome}')
            if session.handshake:
                print(f'G.hs completed {session.handshake.activations} times, '
                      f'last negotiation {session.handshake.seconds:.3f} s')
            print(f'Retrained {session.mode}: net {session.rates[0]:.1f}/{session.rates[1]:.1f} kbit/s (new activation counters)')
        if session.reliable:
            print(f'{session.repeats} repeated PDUs, {session.duplicates} duplicates suppressed')
        for name, receiver in (('down', r), ('up', c)):
            if receiver.timing:
                print(f'{name} clock: {receiver.timing.ppm:+.3f} ppm, '
                      f'peak accepted error {receiver.timing.peak:.4f} samples')
            print(f'{name}: {receiver.rx_data} data + {receiver.rx_sync} sync symbols, '
                  f'{receiver.sync_misses} sync misses, timing {receiver.sync_shift:+d} samples, '
                  f'{receiver.report.corrected} corrected octets, {receiver.report.uncorrectable} failed RS words')
        if args.output:
            args.output.write_bytes(received)
        if args.received_up:
            args.received_up.write_bytes(uploaded)
        print(f'VERIFIED {len(received)} bytes down, {len(uploaded)} up')
    except (ValueError, OSError, init.InitError) as exc:
        p.exit(1, f'ADSL transfer failed: {exc}\n')


if __name__ == '__main__':
    main()
